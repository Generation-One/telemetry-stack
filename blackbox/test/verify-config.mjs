#!/usr/bin/env node
// Docker-free verifier for telemetry-stack Blackbox CEL modules, Prometheus jobs,
// and Grafana alerting rules (09 step 11a & step 2).
//
// Run with Node 22+:
//   node --test blackbox/test/verify-config.mjs
//
// Complements `blackbox/test/test.sh` (which runs against the real prom/blackbox-exporter:v0.30.0
// Docker image on observability/build1): this script parses the exact CEL expressions from
// blackbox/blackbox.yml, evaluates them with CEL's three-valued error semantics (including
// `error && false == false` and `error || true == true`) against every fixture in
// blackbox/test/fixtures/, and cross-checks Prometheus jobs and Grafana alert rules.

import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(HERE, "..", "..");
const BLACKBOX_YML = join(ROOT, "blackbox", "blackbox.yml");
const PROMETHEUS_YML = join(ROOT, "prometheus.yml");
const ALERTS_YAML = join(ROOT, "grafana", "provisioning", "alerting", "local-live-alerts.yaml");
const FIXTURES_DIR = join(HERE, "fixtures");
const TEST_SH = join(HERE, "test.sh");

// ---------------------------------------------------------------------------
// Minimal CEL parser & 3-valued evaluator (supports the subset used in blackbox.yml:
// !, &&, ||, ==, !=, has(x.y), size(x), x.exists(ident, expr), property access, strings, parens)
// ---------------------------------------------------------------------------
const CEL_ERROR = Symbol("CEL_ERROR");

function tokenizeCel(src) {
  const tokens = [];
  let i = 0;
  while (i < src.length) {
    const ch = src[i];
    if (/\s/.test(ch)) {
      i++;
      continue;
    }
    if (src.startsWith("&&", i) || src.startsWith("||", i) || src.startsWith("==", i) || src.startsWith("!=", i)) {
      tokens.push({ type: "op", value: src.slice(i, i + 2) });
      i += 2;
      continue;
    }
    if ("!(),.".includes(ch)) {
      tokens.push({ type: ch, value: ch });
      i++;
      continue;
    }
    if (ch === '"') {
      let j = i + 1;
      let str = "";
      while (j < src.length && src[j] !== '"') {
        if (src[j] === "\\") {
          j++;
          str += src[j];
        } else {
          str += src[j];
        }
        j++;
      }
      if (src[j] !== '"') throw new Error(`Unterminated string in CEL at ${i}`);
      tokens.push({ type: "string", value: str });
      i = j + 1;
      continue;
    }
    if (/[0-9]/.test(ch)) {
      let j = i;
      while (j < src.length && /[0-9]/.test(src[j])) j++;
      tokens.push({ type: "number", value: Number(src.slice(i, j)) });
      i = j;
      continue;
    }
    if (/[a-zA-Z_]/.test(ch)) {
      let j = i;
      while (j < src.length && /[a-zA-Z0-9_]/.test(src[j])) j++;
      const word = src.slice(i, j);
      if (word === "true" || word === "false") {
        tokens.push({ type: "bool", value: word === "true" });
      } else {
        tokens.push({ type: "ident", value: word });
      }
      i = j;
      continue;
    }
    throw new Error(`Unexpected character '${ch}' in CEL at ${i}: ${src}`);
  }
  tokens.push({ type: "eof", value: "" });
  return tokens;
}

function parseCel(src) {
  const tokens = tokenizeCel(src);
  let pos = 0;
  const peek = () => tokens[pos];
  const consume = (type, value) => {
    const t = tokens[pos];
    if (t.type !== type || (value !== undefined && t.value !== value)) {
      throw new Error(`Expected ${type}${value ? ` '${value}'` : ""}, got ${t.type} '${t.value}'`);
    }
    pos++;
    return t;
  };

  function parseOr() {
    let left = parseAnd();
    while (peek().type === "op" && peek().value === "||") {
      consume("op", "||");
      left = { kind: "or", left, right: parseAnd() };
    }
    return left;
  }

  function parseAnd() {
    let left = parseEq();
    while (peek().type === "op" && peek().value === "&&") {
      consume("op", "&&");
      left = { kind: "and", left, right: parseEq() };
    }
    return left;
  }

  function parseEq() {
    let left = parseUnary();
    while (peek().type === "op" && (peek().value === "==" || peek().value === "!=")) {
      const op = consume("op").value;
      left = { kind: op === "==" ? "eq" : "neq", left, right: parseUnary() };
    }
    return left;
  }

  function parseUnary() {
    if (peek().type === "!") {
      consume("!");
      return { kind: "not", expr: parseUnary() };
    }
    return parsePostfix();
  }

  function parsePostfix() {
    let node = parsePrimary();
    while (peek().type === ".") {
      consume(".");
      const member = consume("ident").value;
      if (peek().type === "(") {
        consume("(");
        if (member === "exists") {
          const iterVar = consume("ident").value;
          consume(",");
          const pred = parseOr();
          consume(")");
          node = { kind: "exists", target: node, iterVar, pred };
        } else {
          throw new Error(`Unsupported CEL method .${member}()`);
        }
      } else {
        node = { kind: "member", target: node, field: member };
      }
    }
    return node;
  }

  function parsePrimary() {
    const t = peek();
    if (t.type === "(") {
      consume("(");
      const expr = parseOr();
      consume(")");
      return expr;
    }
    if (t.type === "string" || t.type === "number" || t.type === "bool") {
      pos++;
      return { kind: "lit", value: t.value };
    }
    if (t.type === "ident") {
      pos++;
      if (peek().type === "(") {
        consume("(");
        if (t.value === "has") {
          const arg = parsePostfix();
          consume(")");
          if (arg.kind !== "member") throw new Error("has() requires a field selection");
          return { kind: "has", target: arg.target, field: arg.field };
        }
        if (t.value === "size") {
          const arg = parseOr();
          consume(")");
          return { kind: "size", arg };
        }
        throw new Error(`Unsupported CEL function ${t.value}()`);
      }
      return { kind: "ident", name: t.value };
    }
    throw new Error(`Unexpected token ${t.type} '${t.value}' in CEL`);
  }

  const ast = parseOr();
  consume("eof");
  return ast;
}

// Evaluates a CEL AST with CEL's exact 3-valued error propagation:
//   error && false => false
//   false && error => false
//   error || true  => true
//   true  || error => true
function evalCelAst(node, env) {
  switch (node.kind) {
    case "lit":
      return node.value;
    case "ident":
      return Object.prototype.hasOwnProperty.call(env, node.name) ? env[node.name] : CEL_ERROR;
    case "member": {
      const obj = evalCelAst(node.target, env);
      if (obj === CEL_ERROR || obj === null || typeof obj !== "object" || Array.isArray(obj)) {
        return CEL_ERROR;
      }
      return Object.prototype.hasOwnProperty.call(obj, node.field) ? obj[node.field] : CEL_ERROR;
    }
    case "has": {
      const obj = evalCelAst(node.target, env);
      if (obj === CEL_ERROR || obj === null || typeof obj !== "object" || Array.isArray(obj)) {
        return CEL_ERROR;
      }
      return Object.prototype.hasOwnProperty.call(obj, node.field);
    }
    case "size": {
      const val = evalCelAst(node.arg, env);
      if (Array.isArray(val) || typeof val === "string") return val.length;
      if (val !== null && typeof val === "object" && val !== CEL_ERROR) return Object.keys(val).length;
      return CEL_ERROR;
    }
    case "not": {
      const v = evalCelAst(node.expr, env);
      if (typeof v !== "boolean") return CEL_ERROR;
      return !v;
    }
    case "eq":
    case "neq": {
      const l = evalCelAst(node.left, env);
      const r = evalCelAst(node.right, env);
      if (l === CEL_ERROR || r === CEL_ERROR) return CEL_ERROR;
      const same = l === r;
      return node.kind === "eq" ? same : !same;
    }
    case "and": {
      const l = evalCelAst(node.left, env);
      const r = evalCelAst(node.right, env);
      if (l === false || r === false) return false;
      if (l === true && r === true) return true;
      return CEL_ERROR;
    }
    case "or": {
      const l = evalCelAst(node.left, env);
      const r = evalCelAst(node.right, env);
      if (l === true || r === true) return true;
      if (l === false && r === false) return false;
      return CEL_ERROR;
    }
    case "exists": {
      const arr = evalCelAst(node.target, env);
      if (!Array.isArray(arr)) return CEL_ERROR;
      let sawError = false;
      for (const item of arr) {
        const res = evalCelAst(node.pred, { ...env, [node.iterVar]: item });
        if (res === true) return true;
        if (res !== false) sawError = true;
      }
      return sawError ? CEL_ERROR : false;
    }
    default:
      throw new Error(`Unknown AST node ${node.kind}`);
  }
}

// Simulates blackbox_exporter v0.30.0 prober/http.go:
// - non-200 HTTP status: probe_success=0, probe_failed_due_to_cel=0 (CEL skipped)
// - 200 with invalid JSON: probe_success=0, probe_failed_due_to_cel=1
// - 200 with CEL error or CEL true: probe_success=0, probe_failed_due_to_cel=1
// - 200 with CEL false: probe_success=1, probe_failed_due_to_cel=0
function probeCel(celExpr, rawBody, statusCode = 200) {
  if (statusCode !== 200) return { success: 0, cel: 0 };
  let parsed;
  try {
    parsed = JSON.parse(rawBody);
  } catch {
    return { success: 0, cel: 1 };
  }
  const ast = parseCel(celExpr);
  const val = evalCelAst(ast, { body: parsed });
  if (val === CEL_ERROR || val === true) return { success: 0, cel: 1 };
  if (val === false) return { success: 1, cel: 0 };
  return { success: 0, cel: 1 };
}

// ---------------------------------------------------------------------------
// Config extractors (reads the actual repo YAML files)
// ---------------------------------------------------------------------------
function extractBlackboxModules(text) {
  const modules = new Map();
  const lines = text.split(/\r?\n/);
  let current = null;
  let inCel = false;
  let celIndent = 0;
  let celLines = [];

  const flushCel = () => {
    if (inCel && current) {
      modules.get(current).cel = celLines.join(" ").replace(/\s+/g, " ").trim();
    }
    inCel = false;
    celLines = [];
  };

  for (const line of lines) {
    if (inCel) {
      const m = line.match(/^(\s+)(.+)$/);
      if (m && m[1].length > celIndent) {
        celLines.push(m[2].trim());
        continue;
      }
      flushCel();
    }
    const modMatch = line.match(/^  ([a-z0-9_]+):\s*$/);
    if (modMatch) {
      current = modMatch[1];
      modules.set(current, { cel: null, regexp: [] });
      continue;
    }
    if (!current) continue;
    const celMatch = line.match(/^(\s+)fail_if_body_json_matches_cel:\s*(.*)$/);
    if (celMatch) {
      const val = celMatch[2].trim();
      if (val === ">-" || val === ">" || val === "|-" || val === "|") {
        inCel = true;
        celIndent = celMatch[1].length;
        celLines = [];
      } else {
        modules.get(current).cel = val.replace(/^['"]|['"]$/g, "");
      }
      continue;
    }
    const reMatch = line.match(/^\s+-\s+'(.+)'\s*$/);
    if (reMatch) {
      modules.get(current).regexp.push(reMatch[1]);
    }
  }
  flushCel();
  return modules;
}

function extractPrometheusJobs(text) {
  const jobs = new Map();
  const lines = text.split(/\r?\n/);
  let job = null;
  let lastLabels = null;
  for (const line of lines) {
    if (/^\s*#/.test(line)) continue;
    const jobMatch = line.match(/^\s*-\s+job_name:\s*['"]?([^'"\s]+)['"]?\s*$/);
    if (jobMatch) {
      job = { name: jobMatch[1], entries: [] };
      jobs.set(job.name, job);
      lastLabels = null;
      continue;
    }
    if (!job) continue;
    const labelsMatch = line.match(/^\s*-\s+labels:\s*\{(.+)\}\s*$/);
    if (labelsMatch) {
      lastLabels = {};
      for (const pair of labelsMatch[1].split(",")) {
        const [k, v] = pair.split(":").map((s) => s.trim().replace(/^['"]|['"]$/g, ""));
        if (k) lastLabels[k] = v;
      }
      job.entries.push({ labels: lastLabels, targets: [] });
      continue;
    }
    const inlineTargets = line.match(/^\s*targets:\s*\[(.+)\]\s*$/);
    if (inlineTargets && lastLabels) {
      const items = inlineTargets[1].split(",").map((s) => s.trim().replace(/^['"]|['"]$/g, ""));
      job.entries.at(-1).targets.push(...items);
      continue;
    }
    const listTarget = line.match(/^\s*-\s+['"]?(https?:\/\/[^'"\s]+)['"]?\s*$/);
    if (listTarget && lastLabels) {
      job.entries.at(-1).targets.push(listTarget[1]);
    }
  }
  return jobs;
}

function extractGrafanaRules(text) {
  const rules = [];
  const lines = text.split(/\r?\n/);
  let inGroups = false;
  let currentGroup = null;
  let currentRule = null;
  let inLabels = false;
  let labelsIndent = 0;

  for (const line of lines) {
    if (/^\s*#/.test(line)) continue;
    if (/^groups:/.test(line)) {
      inGroups = true;
      continue;
    }
    if (/^[a-zA-Z]/.test(line)) {
      inGroups = false;
      currentRule = null;
      inLabels = false;
      continue;
    }
    if (!inGroups) continue;
    const groupMatch = line.match(/^\s{4}name:\s*(.+)$/);
    if (groupMatch) {
      currentGroup = groupMatch[1].trim();
      continue;
    }
    const uidMatch = line.match(/^\s*-\s+uid:\s*(\S+)\s*$/);
    if (uidMatch) {
      currentRule = {
        group: currentGroup,
        uid: uidMatch[1],
        title: null,
        expr: null,
        forDuration: null,
        noDataState: null,
        execErrState: null,
        labels: {},
      };
      rules.push(currentRule);
      inLabels = false;
      continue;
    }
    if (!currentRule) continue;

    if (inLabels) {
      const lm = line.match(/^(\s+)([a-zA-Z0-9_]+):\s*(.+)$/);
      if (lm && lm[1].length > labelsIndent) {
        currentRule.labels[lm[2]] = lm[3].trim().replace(/^['"]|['"]$/g, "");
        continue;
      }
      inLabels = false;
    }

    const titleMatch = line.match(/^\s+title:\s*(.+)$/);
    if (titleMatch) currentRule.title = titleMatch[1].trim().replace(/^['"]|['"]$/g, "");
    const exprMatch = line.match(/^\s+expr:\s*'(.+)'\s*$/);
    if (exprMatch) currentRule.expr = exprMatch[1];
    const forMatch = line.match(/^\s+for:\s*(\S+)\s*$/);
    if (forMatch) currentRule.forDuration = forMatch[1];
    const noDataMatch = line.match(/^\s+noDataState:\s*(\S+)\s*$/);
    if (noDataMatch) currentRule.noDataState = noDataMatch[1];
    const execErrMatch = line.match(/^\s+execErrState:\s*(\S+)\s*$/);
    if (execErrMatch) currentRule.execErrState = execErrMatch[1];
    const labelsStart = line.match(/^(\s+)labels:\s*$/);
    if (labelsStart) {
      inLabels = true;
      labelsIndent = labelsStart[1].length;
    }
  }
  return rules;
}

const blackboxText = readFileSync(BLACKBOX_YML, "utf8");
const prometheusText = readFileSync(PROMETHEUS_YML, "utf8");
const alertsText = readFileSync(ALERTS_YAML, "utf8");
const modules = extractBlackboxModules(blackboxText);
const promJobs = extractPrometheusJobs(prometheusText);
const grafanaRules = extractGrafanaRules(alertsText);

// ---------------------------------------------------------------------------
// 1. Verify every CEL module against every fixture (including all test.sh cases)
// ---------------------------------------------------------------------------
describe("Blackbox CEL modules against fixtures", () => {
  const booksCleanCases = [
    ["22-noc-books-clean.json", 1, 0, 1, 0],
    ["23-noc-books-planted-gap.json", 0, 1, 1, 0],
    ["24-noc-books-run-error.json", 0, 1, 1, 0],
    ["25-noc-books-stale.json", 1, 0, 0, 1],
    ["26-noc-books-no-report.json", 1, 0, 0, 1],
    ["27-noc-books-store-error.json", 1, 0, 0, 1],
    ["28-noc-books-unknown.json", 1, 0, 0, 1],
    ["29-noc-db-down-books-clean.json", 1, 0, 1, 0],
    ["30-noc-books-missing.json", 0, 1, 0, 1],
    ["31-noc-books-no-status.json", 0, 1, 0, 1],
    ["13-not-json.txt", 0, 1, 0, 1],
    ["16-no-overall-status.json", 0, 1, 0, 1],
    ["17-unhealthy-empty-items.json", 0, 1, 0, 1],
    ["18-unhealthy-no-items-field.json", 0, 1, 0, 1],
    ["21-empty-object.json", 0, 1, 0, 1],
  ];

  it("both books-check modules exist and parse cleanly as CEL", () => {
    for (const name of ["health_books_unhealthy", "health_books_degraded"]) {
      const mod = modules.get(name);
      assert.ok(mod, `Module ${name} missing from blackbox/blackbox.yml`);
      assert.ok(mod.cel, `Module ${name} has no fail_if_body_json_matches_cel`);
      assert.doesNotThrow(() => parseCel(mod.cel), `Module ${name} CEL failed to parse`);
    }
  });

  for (const [fixture, uSucc, uCel, dSucc, dCel] of booksCleanCases) {
    it(`fixture ${fixture} -> unhealthy=(${uSucc},${uCel}), degraded=(${dSucc},${dCel})`, () => {
      const raw = readFileSync(join(FIXTURES_DIR, fixture), "utf8");
      assert.deepEqual(probeCel(modules.get("health_books_unhealthy").cel, raw), { success: uSucc, cel: uCel });
      assert.deepEqual(probeCel(modules.get("health_books_degraded").cel, raw), { success: dSucc, cel: dCel });
    });
  }

  it("HTTP 404 (pre-PR-#31 NOC or down target) yields success=0, cel=0 for both books modules", () => {
    for (const name of ["health_books_unhealthy", "health_books_degraded"]) {
      assert.deepEqual(probeCel(modules.get(name).cel, "404 page not found", 404), { success: 0, cel: 0 });
    }
  });

  it("adversarial malformed JSON shapes fail closed (no CEL error && false bypass)", () => {
    const adversarial = [
      '{"overallStatus":"Healthy","items":null}',
      '{"overallStatus":"Healthy","items":"bad"}',
      '{"overallStatus":"Healthy","items":[null]}',
      '{"overallStatus":"Healthy","items":[{"id":123,"status":"Healthy"}]}',
      '{"overallStatus":"Healthy","items":[{"id":"BOOKS_CHECK","status":null}]}',
      '{"overallStatus":"Healthy","items":[{"id":"BOOKS_CHECK","status":""}]}',
    ];
    for (const body of adversarial) {
      assert.deepEqual(
        probeCel(modules.get("health_books_unhealthy").cel, body),
        { success: 0, cel: 1 },
        `health_books_unhealthy must fail closed on ${body}`,
      );
    }
    // Unrecognized status string fails health_books_unhealthy (fail closed)
    const unrecognized = '{"overallStatus":"Unhealthy","items":[{"id":"BOOKS_CHECK","status":"Broken"}]}';
    assert.deepEqual(probeCel(modules.get("health_books_unhealthy").cel, unrecognized), { success: 0, cel: 1 });
    // Duplicate BOOKS_CHECK items where one is Healthy and one is Unhealthy still fails
    const dup = '{"overallStatus":"Unhealthy","items":[{"id":"BOOKS_CHECK","status":"Healthy"},{"id":"BOOKS_CHECK","status":"Unhealthy"}]}';
    assert.deepEqual(probeCel(modules.get("health_books_unhealthy").cel, dup), { success: 0, cel: 1 });
  });

  it("all existing health_* CEL modules still pass every fixture referenced in blackbox/test/test.sh", () => {
    const testSh = readFileSync(TEST_SH, "utf8");
    const explicitChecks = [...testSh.matchAll(/^check\s+(\S+)\s+(\S+)\s+([01])(?:\s+([01-]))?/gm)];
    assert.ok(explicitChecks.length >= 45, `Expected >=45 explicit checks in test.sh, saw ${explicitChecks.length}`);
    for (const [, modName, fixture, expSuccStr, expCelArg] of explicitChecks) {
      const mod = modules.get(modName);
      assert.ok(mod, `test.sh references unknown module ${modName}`);
      if (!mod.cel) continue; // regex-only module (health_ready)
      const expSucc = Number(expSuccStr);
      const expCel = expCelArg === undefined ? 1 - expSucc : Number(expCelArg);
      const fixturePath = join(FIXTURES_DIR, fixture);
      const exists = existsSync(fixturePath);
      const res = exists
        ? probeCel(mod.cel, readFileSync(fixturePath, "utf8"), 200)
        : probeCel(mod.cel, "", 404);
      assert.deepEqual(res, { success: expSucc, cel: expCel }, `test.sh check ${modName} ${fixture}`);
    }
  });

  it("BOOKS_CHECK fixtures contain no sensitive amounts, currencies, Stripe/order IDs, or PII", () => {
    const forbidden = ["sk_live", "sk_test", "txn_", "tr_", "pi_", "eur", "EUR", "€", "$"];
    for (let n = 22; n <= 31; n++) {
      const name = readFileSync(TEST_SH, "utf8").match(new RegExp(`${n}-noc-[a-z0-9-]+\\.json`))?.[0];
      assert.ok(name, `Fixture ${n}-noc-*.json should be tested in test.sh`);
      const text = readFileSync(join(FIXTURES_DIR, name), "utf8");
      for (const word of forbidden) {
        assert.ok(!text.includes(word), `Fixture ${name} must not contain '${word}'`);
      }
    }
  });
});

// ---------------------------------------------------------------------------
// 2. Cross-check Prometheus jobs, Blackbox modules, and Grafana alerting rules
// ---------------------------------------------------------------------------
describe("Prometheus & Grafana wiring for BOOKS_CHECK alerts", () => {
  it("every Prometheus probe entry references a module defined in blackbox/blackbox.yml", () => {
    for (const job of promJobs.values()) {
      for (const entry of job.entries) {
        if (!entry.labels.module) continue;
        assert.ok(
          modules.has(entry.labels.module),
          `Job ${job.name} references unknown blackbox module '${entry.labels.module}'`,
        );
      }
    }
  });

  it("local-books-check and dev1-books-check probe the expected NOC /api/health/status URLs with both modules", () => {
    const live = promJobs.get("local-books-check");
    assert.ok(live, "Missing Prometheus job local-books-check");
    assert.deepEqual(
      live.entries.map((e) => ({ module: e.labels.module, box: e.labels.box, kind: e.labels.kind, env: e.labels.env, targets: e.targets })),
      [
        { module: "health_books_unhealthy", box: "srv2", kind: "noc", env: undefined, targets: ["https://noc.generation.one/api/health/status"] },
        { module: "health_books_degraded", box: "srv2", kind: "noc", env: undefined, targets: ["https://noc.generation.one/api/health/status"] },
      ],
    );

    const dev1 = promJobs.get("dev1-books-check");
    assert.ok(dev1, "Missing Prometheus job dev1-books-check");
    assert.deepEqual(
      dev1.entries.map((e) => ({ module: e.labels.module, box: e.labels.box, kind: e.labels.kind, env: e.labels.env, targets: e.targets })),
      [
        { module: "health_books_unhealthy", box: "dev1", kind: "noc", env: "test", targets: ["https://fogbox-dev1.generation.one/global-noc/api/health/status"] },
        { module: "health_books_degraded", box: "dev1", kind: "noc", env: "test", targets: ["https://fogbox-dev1.generation.one/global-noc/api/health/status"] },
      ],
    );
  });

  it("all Grafana rule UIDs are unique and within Grafana's 40-char limit", () => {
    const seen = new Set();
    for (const rule of grafanaRules) {
      assert.ok(rule.uid.length <= 40, `Rule UID ${rule.uid} exceeds 40 chars`);
      assert.match(rule.uid, /^[a-zA-Z0-9_-]+$/, `Rule UID ${rule.uid} has invalid characters`);
      assert.ok(!seen.has(rule.uid), `Duplicate Grafana rule UID: ${rule.uid}`);
      seen.add(rule.uid);
    }
  });

  it("every Grafana rule PromQL job/module selector matches a real Prometheus target", () => {
    for (const rule of grafanaRules) {
      assert.ok(rule.expr, `Rule ${rule.uid} missing PromQL expr`);
      const jobMatch = rule.expr.match(/job="([^"]+)"/);
      assert.ok(jobMatch, `Rule ${rule.uid} expr missing job selector: ${rule.expr}`);
      const job = promJobs.get(jobMatch[1]);
      assert.ok(job, `Rule ${rule.uid} queries unknown Prometheus job '${jobMatch[1]}'`);
      const modMatch = rule.expr.match(/module="([^"]+)"/);
      if (modMatch) {
        const hasMod = job.entries.some((e) => e.labels.module === modMatch[1]);
        assert.ok(hasMod, `Rule ${rule.uid} queries module '${modMatch[1]}' not present in job '${job.name}'`);
      }
    }
  });

  it("books-check Grafana rules have expected hold times, labels, titles, and notification routing", () => {
    const byUid = new Map(grafanaRules.map((r) => [r.uid, r]));

    const liveU = byUid.get("local-books-check-unhealthy");
    assert.ok(liveU, "Missing rule local-books-check-unhealthy");
    assert.equal(liveU.forDuration, "15m");
    assert.equal(liveU.noDataState, "OK");
    assert.equal(liveU.execErrState, "OK");
    assert.equal(liveU.labels.team, "local-platform");
    assert.equal(liveU.labels.severity, "critical");
    assert.equal(liveU.labels.env, undefined, "Live rule must not carry env=test");
    assert.ok(!/test box/i.test(liveU.title));

    const liveD = byUid.get("local-books-check-degraded");
    assert.ok(liveD, "Missing rule local-books-check-degraded");
    assert.equal(liveD.forDuration, "1h");
    assert.equal(liveD.noDataState, "OK");
    assert.equal(liveD.execErrState, "OK");
    assert.equal(liveD.labels.team, "local-platform");
    assert.equal(liveD.labels.severity, "warning");
    assert.equal(liveD.labels.env, undefined, "Live rule must not carry env=test");

    const devU = byUid.get("local-testbox-books-unhealthy");
    assert.ok(devU, "Missing rule local-testbox-books-unhealthy");
    assert.equal(devU.forDuration, "15m");
    assert.equal(devU.labels.team, "local-platform");
    assert.equal(devU.labels.env, "test");
    assert.match(devU.title, /test box \(dev1\)/i);

    const devD = byUid.get("local-testbox-books-degraded");
    assert.ok(devD, "Missing rule local-testbox-books-degraded");
    assert.equal(devD.forDuration, "1h");
    assert.equal(devD.labels.team, "local-platform");
    assert.equal(devD.labels.env, "test");
    assert.match(devD.title, /test box \(dev1\)/i);

    // Webhook secret stays file-referenced (never hardcoded)
    assert.match(alertsText, /\$__file\{\/etc\/grafana\/provisioning\/secrets\/local-live-alerts-webhook-url\}/);
  });
});
