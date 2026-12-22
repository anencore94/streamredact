import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createScanner } from "./streamredact.mjs";

const wasm = readFileSync(process.env.STREAMREDACT_WASM);
const reference = JSON.parse(readFileSync(process.env.STREAMREDACT_ORACLE, "utf8"));
const scan = await createScanner(wasm, reference.policy);
let count = 0;
for (const { padding, text, hit } of reference.cases) {
  const input = Buffer.from(" ".repeat(padding) + text);
  for (const width of (padding ? [127, 16384, 65536, 100000] : [1, 7, 512])) {
    scan.begin();
    for (let i = 0; i < input.length; i += width) scan.push(input.subarray(i, i+width));
    assert.deepEqual(scan.finish(), hit);
    count++;
  }
}
// A file reader may overwrite its scratch buffer immediately after push.
for (const start of [0, 65525, 65531, 131073]) {
  scan.begin();
  scan.push(Buffer.alloc(start, 32));
  const scratch = new Uint8Array(1);
  for (const value of Buffer.from("DEMO-123456")) {
    scratch[0] = value;
    scan.push(scratch);
    scratch[0] = 0;
  }
  assert.deepEqual(scan.finish(), {family: 0, rule: 0, start, end: start + 11});
}
// WASM keeps the block-only verdict for the same long UTF-8 field that
// the native Go writer can mask. Offsets are bytes, including split scalars.
const gap = Buffer.from("한🙂".repeat(65536));
for (const [tail, hit] of [["DEMO-123456", true], ["DEMO-12345X", false]]) {
  scan.begin();
  scan.push(gap.subarray(0, 65536));
  scan.push(gap.subarray(65536));
  scan.push(Buffer.from(tail));
  assert.deepEqual(scan.finish(), hit
    ? {family: 0, rule: 0, start: gap.length, end: gap.length + 11}
    : null);
}
await assert.rejects(createScanner(wasm, { ...reference.policy, dlp_cross_turn: true }));
assert.throws(() => scan.finish());
const oversized = await createScanner(wasm, {dlp_patterns:["DEMO"]});
oversized.begin();
assert.throws(() => oversized.push(new Uint8Array(16 * 1024 * 1024 + 1)));
assert.throws(() => oversized.finish());
const { instance: { exports: abi } } = await WebAssembly.instantiate(wasm);
assert.equal(abi.sdlp_v1_complete, undefined, "large native field loans must stay outside the WASM ABI");
assert.equal(abi.sdlp_v1_field, undefined, "native borrowed fields must stay outside the WASM ABI");
assert.equal(abi.sdlp_v1_mask_text, undefined, "WASM callers must block matches without a native text writer");
assert.equal(abi.sdlp_v1_json, undefined, "native Go callbacks must stay outside the WASM ABI");
assert.throws(() => abi.memory.grow(1024), RangeError);
assert.equal(abi.dlp_begin(), -1);
assert.equal(abi.dlp_finish(), -1);
assert.equal(abi.dlp_push(1), -1);
assert.equal(abi.dlp_configure(65537), -1);
assert.equal(abi.dlp_result(0), -1);
// Exercise raw ABI splits independently of both coalescing hosts.
const ptr = abi.dlp_buffer();
function stage(bytes) {
  new Uint8Array(abi.memory.buffer, ptr, bytes.length).set(bytes);
  return bytes.length;
}
// The new native host shares Rust's Field implementation. The WASM host
// must still reject oversized pushes, drop the failed field and recover.
assert.equal(abi.dlp_configure(stage(Buffer.from(JSON.stringify(reference.policy)))), 0);
assert.equal(abi.dlp_begin(), 0);
assert.equal(abi.dlp_push(65537), -1);
assert.equal(abi.dlp_finish(), -1);
for (const { padding, text, hit } of reference.cases) {
  const data = Buffer.from(" ".repeat(padding) + text);
  for (const width of [511, 4096, 65536]) {
    assert.equal(abi.dlp_begin(), 0);
    for (let i = 0; i < data.length; i += width) {
      assert.equal(abi.dlp_push(stage(data.subarray(i, i+width))), 0);
    }
    assert.equal(abi.dlp_finish(), hit === null ? 0 : 1);
    if (hit) assert.deepEqual([0,1,2,3].map(i => abi.dlp_result(i)),
      [hit.family, hit.rule, hit.start, hit.end]);
  }
}
// Built-in presets: a JavaScript host loads the same named rules as Rust and Python.
const presets = await createScanner(wasm, {dlp_presets: ["secrets", "pii-kr"]});
const key = Buffer.from("upload key " + ["AKIA", "Q7ZK3M2PLX4WN8RT"].join(""));
for (let cut = 0; cut <= key.length; cut++) {
  presets.begin();
  presets.push(key.subarray(0, cut));
  presets.push(key.subarray(cut));
  assert.deepEqual(presets.finish(), {family: 0, rule: 0, start: 11, end: 31});
}
for (const [text, expected] of [["card 4111 1111 1111 1111", true], ["card 4111 1111 1111 1112", false],
                                ["plain release notes", false]]) {
  presets.begin();
  presets.push(Buffer.from(text));
  assert.equal(presets.finish() !== null, expected, text);
}
await assert.rejects(createScanner(wasm, {dlp_presets: ["unknown"]}));
console.log(count, "native Rust / JavaScript decisions and byte ranges matched");

// The optional byte lab keeps split identifiers out of every emitted prefix.
if (abi.dlp_preview) {
  const stage = text => {
    const bytes = Buffer.from(text);
    new Uint8Array(abi.memory.buffer, abi.dlp_buffer(), bytes.length).set(bytes);
    return bytes.length;
  };
  assert.equal(abi.dlp_configure(stage('{"dlp_patterns":["DEMO-[0-9]{6}"]}')), 0);
  const size = abi.dlp_preview(stage("a DEMO-123456!"), 4);
  assert.equal(Buffer.from(abi.memory.buffer, abi.dlp_buffer(), size).toString(), "a !");
  const trace = new DataView(abi.memory.buffer, abi.dlp_buffer() + 4096);
  for (const i of [0, 4, 8]) assert(trace.getUint16(i, true) <= 2);
  // Replacement includes a split ID and leaves the incomplete suffix intact.
  const marked = abi.dlp_preview_marker(stage("a DEMO-123456! DEMO-12"), 4);
  assert.equal(Buffer.from(abi.memory.buffer, abi.dlp_buffer(), marked).toString(), "a [ID]! DEMO-12");
  assert.equal(abi.dlp_begin(), 0);
  assert.equal(abi.dlp_preview_marker(0, 1), -1);
  assert.equal(abi.dlp_finish(), 0);
}

// An operator's card rule keeps its index and checksum when presets overlap.
const cards = await createScanner(wasm, {
  dlp_patterns: [String.raw`\b[0-9](?:[ -]?[0-9]){12,18}\b`],
  dlp_luhn: [0],
  dlp_presets: ["finance", "pii-kr"],
});
for (const [number, expected] of [["4111111111111111", 0], ["4111111111111112", undefined]]) {
  cards.begin();
  cards.push(Buffer.from(number.slice(0, 7)));
  cards.push(Buffer.from(number.slice(7)));
  assert.equal(cards.finish()?.rule, expected);
}
await assert.rejects(createScanner(wasm, {dlp_presets: ["finance"], dlp_luhn: [0]}));
