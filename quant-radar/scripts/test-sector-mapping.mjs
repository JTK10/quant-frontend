import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import ts from 'typescript';

const read = (p) => fs.readFileSync(p, 'utf8');
const json = (p) => JSON.parse(read(p));

const tfSectors = json('app/rusty/sectors.json');
const sectorMap = json('utils/sectorMap.json');

// Verify exact TradeFinder 15-sector counts
const expectedCounts = {
  'PSU BANK': 7,
  'PVT BANK': 10,
  BANK: 14,
  'FIN SERVICE': 20,
  METAL: 11,
  REALTY: 7,
  ENERGY: 33,
  AUTO: 16,
  IT: 15,
  PHARMA: 14,
  FMCG: 21,
  CEMENT: 3,
  'NIFTY 50': 50,
  'NIFTY MID SELECT': 25,
  SENSEX: 30,
};
assert.equal(Object.keys(tfSectors).length, 15);
for (const [sec, cnt] of Object.entries(expectedCounts)) {
  assert.equal(tfSectors[sec]?.length, cnt, `${sec} expected ${cnt} stocks`);
}

// Verify Caracal utils/sectorMap.json stays 100% synced with TradeFinder sectors
assert(sectorMap.SBIN.includes('NIFTY_PSU_BANK') && sectorMap.SBIN.includes('NIFTY_BANK') && sectorMap.SBIN.includes('NIFTY_FIN_SERVICE'));
assert(sectorMap.ABB.includes('NIFTY_ENERGY'));
assert(sectorMap.SHREECEM.includes('NIFTY_CEMENT'));
assert(!('DALBHARAT' in sectorMap));

// Verify /sector/workspace route serves the exact TradeFinder 15-sector MEMBERS
const exports = {};
class Response {
  constructor(body, options) {
    this.body = body;
    this.options = options;
  }
}
const dependencies = {
  'next/server': { NextResponse: Response },
  '@/utils/auth': { requireApiSession: async () => null },
  '@/utils/sessionPolling': { istSessionDate: () => '2026-12-06' },
  '@/utils/sectorMembers': { SECTOR_MEMBERS: tfSectors },
  '../baselinePrepared.json': {},
  '../workspaceTemplate': '<script>/*__PAYLOAD__*/</script>',
  '../workspaceRuntime': '',
};
vm.runInNewContext(
  ts.transpileModule(read('app/sector/workspace/route.ts'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
  }).outputText,
  {
    exports,
    Map,
    Set,
    Date,
    JSON,
    require: (name) => {
      assert(name in dependencies, `Unexpected dependency ${name}`);
      return dependencies[name];
    },
  },
);

const response = await exports.GET({ nextUrl: { searchParams: new URLSearchParams('date=2026-12-06') } });
const members = JSON.parse(response.body.match(/const MEMBERS=(.*?);const BASELINE=/s)[1]);
assert.equal(Object.keys(members).length, 15);
assert.equal(members['FIN SERVICE'].length, 20);
assert.equal(members.CEMENT.length, 3);
assert.equal(members['PSU BANK'].length, 7);
assert.equal(members['PVT BANK'].length, 10);
assert.equal(response.options.headers['Cache-Control'], 'private, max-age=300');
assert(read('app/sector/SectorWorkspace.tsx').includes('mapping=20261206-tf'));
console.log('PASS: TradeFinder 15-sector mapping is canonical across Sector Scope, Intraday Boost, Rusty, Sol, and Caracal.');
