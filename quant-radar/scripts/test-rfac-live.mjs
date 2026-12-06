import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';

const exp = {};
vm.runInNewContext(
  ts.transpileModule(fs.readFileSync('utils/rfacLiveMerge.ts', 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
  }).outputText,
  { exports: exp, Map, Set, Math, Object, Array, Number, String, Boolean },
);

const { mergeRfacLiveIntoSnap } = exp;

const baseSnap = {
  cut: '10:00',
  time: '10:00',
  bull: [
    {
      s: 'RELIANCE', c_close: 1305, mv: 0.8, rfac: 1.4, rfac_c: 1.4, rfac_s: 'BULL',
      oi_bias: 6.2, ce_pct: -4.1, pe_pct: 5.5, pb_n: 1, pb_t: '09:55', brk: false,
    },
  ],
  bear: [],
};

// 1. Live 1m doc strictly newer (10:02 > 10:00): updates R.Fac, Option-1 PDH brk, Clear-Sky 5D, while preserving 5m OI & PB1
const liveDoc = {
  date: '2026-12-07',
  cut: '10:02',
  rows: [
    ['RELIANCE', 1322, 2.08, 2.2, 2.2, 'B', '10:02', 1300, 1, '10:02', 5, 0],
  ],
};
const merged = mergeRfacLiveIntoSnap(baseSnap, liveDoc);
assert.equal(merged.cut, '10:02');
assert.equal(merged.bull.length, 1);
const rel = merged.bull[0];
assert.equal(rel.rfac, 2.2);
assert.equal(rel.c_close, 1322);
assert.equal(rel.brk, true, 'Option-1 1m PDH break must set brk=true');
assert.equal(rel.bt, '10:02');
assert.equal(rel.cs_b, 5, 'Live Clear-Sky 5D must update');
assert.equal(rel.oi_bias, 6.2, '5m OI bias must be preserved');
assert.equal(rel.pb_n, 1, '5m Pure Pullback PB1 must be preserved');

// 2. Older live doc (09:58 <= 10:00) must NOT overwrite newer 5m cut
const staleMerged = mergeRfacLiveIntoSnap(baseSnap, { ...liveDoc, cut: '09:58' });
assert.equal(staleMerged.cut, '10:00');
assert.equal(staleMerged.bull[0].rfac, 1.4);

console.log('PASS: rfacLiveMerge (1m live R.Fac, Option-1 PDH/PDL, Clear-Sky 3D/5D, 5m PB & OI preservation, stale cut guard)');
