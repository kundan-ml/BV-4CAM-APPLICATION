// No live services, user accounts, credentials or production writes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const Module = require('node:module');
const ts = require('typescript');
const { NextRequest } = require('next/server');
const filename = path.resolve(__dirname, '../src/lib/request-origin.ts');
const compiled = new Module(filename, module);
compiled._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2017 },
}).outputText, filename);
const { requestOrigin, isSameOriginMutation } = compiled.exports;
const request = (headers, url = 'http://127.0.0.1:3000/api/backend/auth/login') => new NextRequest(url, { method: 'POST', headers });

for (const host of ['127.0.0.1:3000', '[::1]:3000', 'localhost:3000', '192.168.1.50:3000', 'inspection.example:3000']) {
  const origin = `http://${host}`;
  const req = request({ Host: host, Origin: origin, 'Sec-Fetch-Site': 'same-origin' }, `${origin}/api/backend/auth/login`);
  assert.equal(requestOrigin(req), origin);
  assert(isSameOriginMutation(req), `${origin} is a legitimate application origin`);
}
assert.equal(request({ Host: '127.0.0.1:3000' }).nextUrl.origin, 'http://localhost:3000', 'Exercise the actual NextURL normalization regression');
assert(isSameOriginMutation(request({ Host: '127.0.0.1:3000' })), 'Native clients may omit Origin; auth is checked separately');
assert(isSameOriginMutation(request({ Origin: 'http://localhost:3000' })), 'Direct handler calls without Host use the URL');
assert(isSameOriginMutation(request({ Host: 'inspection.example', Origin: 'https://inspection.example', 'X-Forwarded-Proto': 'https' })), 'TLS termination retains browser-facing scheme');
assert.equal(requestOrigin(request({ Host: 'inspection.example', 'X-Forwarded-Proto': 'https' })), 'https://inspection.example');

for (const headers of [
  { Host: '127.0.0.1:3000', Origin: 'http://localhost:3000' },
  { Host: '127.0.0.1:3000', Origin: 'http://127.0.0.1:3001' },
  { Host: '127.0.0.1:3000', Origin: 'https://127.0.0.1:3000' },
  { Host: '127.0.0.1:3000', Origin: 'https://foreign.example', 'X-Forwarded-Host': 'foreign.example', 'X-Forwarded-Proto': 'https' },
  { Host: '127.0.0.1:3000', Origin: 'http://127.0.0.1:3000', 'Sec-Fetch-Site': 'cross-site' },
  { 'Sec-Fetch-Site': 'cross-site' },
  ...['null', '', 'garbage', 'http://127.0.0.1:3000/', 'http://127.0.0.1:3000/path', 'http://user@127.0.0.1:3000', 'https://foreign.example'].map(Origin => ({ Host: '127.0.0.1:3000', Origin })),
  ...['foreign.example@127.0.0.1:3000', '127.0.0.1:3000/path', '127.0.0.1:3000,foreign.example', '', 'bad host'].map(Host => ({ Host, Origin: 'http://127.0.0.1:3000' })),
  ...['https,http', 'file', 'https://foreign.example'].map(protocol => ({ Host: '127.0.0.1:3000', Origin: 'http://127.0.0.1:3000', 'X-Forwarded-Proto': protocol })),
]) assert(!isSameOriginMutation(request(headers)), JSON.stringify(headers));

console.log('Request origin checks passed: real NextURL loopback regression, LAN, TLS, native clients, strict host/port/scheme and cross-site rejection.');
