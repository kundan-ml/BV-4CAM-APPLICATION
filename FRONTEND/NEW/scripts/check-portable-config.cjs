const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const Module = require('node:module');
const vm = require('node:vm');
const ts = require('typescript');
const { NextRequest } = require('next/server');

function load(relative, stubs = {}) {
  const filename = path.resolve(__dirname, '..', relative);
  const compiled = new Module(filename, module);
  compiled.paths = Module._nodeModulePaths(path.dirname(filename));
  const originalRequire = compiled.require.bind(compiled);
  compiled.require = name => Object.hasOwn(stubs, name) ? stubs[name] : originalRequire(name);
  compiled._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2017, esModuleInterop: true },
  }).outputText, filename);
  return compiled.exports;
}

const envNames = ['BACKEND_API_URL', 'NEXT_PUBLIC_API_URL', 'LENS_UI_CONFIG_FILE', 'LENS_BACKEND_WS_URL', 'LENS_PORTABLE_BUILD', 'NEXT_DIST_DIR'];
const originals = Object.fromEntries(envNames.map(name => [name, process.env[name]]));
const originalFetch = global.fetch;
const temporary = fs.mkdtempSync(path.join(os.tmpdir(), 'lens-portable-config-'));
const restoreEnv = (name, value) => value === undefined ? delete process.env[name] : process.env[name] = value;

async function main() {
  for (const name of envNames) delete process.env[name];
  const config = load('src/lib/server-config.ts');
  assert.equal(config.getBackendApiUrl(), 'http://localhost:8000/api/v1');
  assert.equal(config.getUiConfigPath(), path.join(process.cwd(), 'config', 'ui-preferences.json'));
  assert.equal(load('next.config.ts').default.output, undefined, 'Development output must stay unchanged.');
  assert.equal(load('next.config.ts').default.distDir, '.next');
  process.env.LENS_PORTABLE_BUILD = '1';
  process.env.NEXT_DIST_DIR = '.next-portable';
  assert.equal(load('next.config.ts').default.output, 'standalone');
  assert.equal(load('next.config.ts').default.distDir, '.next-portable');
  assert.equal(load('next.config.ts').default.outputFileTracingRoot, path.resolve(__dirname, '..'));

  const context = { window: {} };
  vm.runInNewContext(config.runtimeClientConfigScript(), context);
  assert.equal(context.window.__LENS_RUNTIME_CONFIG__.backendWsUrl, undefined);
  process.env.LENS_BACKEND_WS_URL = 'http://127.0.0.1:8427/api/v1</script>\u2028\u2029';
  const script = config.runtimeClientConfigScript();
  assert(!script.includes('<'), 'Runtime JSON must never terminate the enclosing HTML script.');
  assert(!script.includes('\u2028') && !script.includes('\u2029'));
  vm.runInNewContext(script, context);
  assert.equal(context.window.__LENS_RUNTIME_CONFIG__.backendWsUrl, process.env.LENS_BACKEND_WS_URL);
  assert(!script.includes('8428'), 'Server API endpoint must not be exposed in the client script.');

  const uiPath = path.join(temporary, 'data with spaces', 'ui-preferences.json');
  process.env.LENS_UI_CONFIG_FILE = uiPath;
  process.env.BACKEND_API_URL = 'http://127.0.0.1:8428/api/v1/';
  process.env.NEXT_PUBLIC_API_URL = 'http://stale-build.example/api/v1';
  assert.equal(config.getUiConfigPath(), uiPath);
  assert.equal(config.getBackendApiUrl(), 'http://127.0.0.1:8428/api/v1');
  const defaults = { theme: 'premium-white' };
  const stubs = {
    '@/lib/server-config': config,
    '@/lib/default-ui-config': { getDefaultUiPreferences: () => defaults },
    '@/lib/permissions': load('src/lib/permissions.ts'),
    '@/lib/request-origin': load('src/lib/request-origin.ts'),
  };
  const route = load('src/app/api/ui-config/route.ts', stubs);
  const access = load('src/app/api/ui-config/access/route.ts', stubs);
  assert.deepEqual(await (await route.GET()).json(), defaults, 'Fresh portable installs must load bundled UI defaults.');
  let role = 'Superuser';
  let loggedIn = true;
  const urls = [];
  global.fetch = async (url, options) => {
    urls.push(String(url));
    assert.equal(options.cache, 'no-store');
    return new Response(JSON.stringify({ logged_in: loggedIn, role }), { headers: { 'Content-Type': 'application/json' } });
  };
  const preferences = { theme: 'dark', density: 'compact' };
  const request = value => new Request('http://localhost/api/ui-config', { method: 'PUT', body: JSON.stringify(value), headers: { 'Content-Type': 'application/json' } });
  assert.equal((await route.PUT(request(preferences))).status, 200);
  for (const host of ['127.0.0.1:3000', '[::1]:3000', 'localhost:3000']) {
    const loopback = new NextRequest(`http://${host}/api/ui-config`, { method: 'PUT', body: JSON.stringify(preferences), headers: { Host: host, Origin: `http://${host}`, 'Content-Type': 'application/json', 'Sec-Fetch-Site': 'same-origin' } });
    assert.equal((await route.PUT(loopback)).status, 200, `UI settings work on ${host}`);
  }
  const authCalls = urls.length;
  const foreign = new NextRequest('http://127.0.0.1:3000/api/ui-config', { method: 'PUT', body: JSON.stringify({ theme: 'unauthorized' }), headers: { Host: '127.0.0.1:3000', Origin: 'https://foreign.example', 'X-Forwarded-Host': 'foreign.example', 'Content-Type': 'application/json' } });
  assert.equal((await route.PUT(foreign)).status, 403);
  assert.equal(urls.length, authCalls, 'Cross-origin UI writes are rejected before authorization or disk access');
  assert.deepEqual(JSON.parse(fs.readFileSync(uiPath, 'utf8')), preferences);
  assert.deepEqual(await (await route.GET()).json(), preferences);
  assert.deepEqual(fs.readdirSync(path.dirname(uiPath)), ['ui-preferences.json'], 'Atomic saves must leave no temporary file after success.');
  assert.equal((await (await access.GET(request(preferences))).json()).canCustomize, true);
  for (role of ['Administrator', 'Service', 'Tester', 'Operator', 'NoUser']) {
    assert.equal((await route.PUT(request({ theme: 'unauthorized' }))).status, 403, `${role} cannot change shared UI preferences`);
    assert.deepEqual(JSON.parse(fs.readFileSync(uiPath, 'utf8')), preferences, 'Rejected writes must preserve shared preferences.');
    assert.equal((await (await access.GET(request(preferences))).json()).canCustomize, false, `${role} has no UI adjustment access`);
  }
  role = 'Superuser'; loggedIn = false;
  assert.equal((await route.PUT(request(preferences))).status, 403, 'Signed-out Superuser cannot write');
  assert.equal((await (await access.GET(request(preferences))).json()).canCustomize, false);
  const permissions = stubs['@/lib/permissions'];
  assert(permissions.hasAdministratorAccess('Superuser'));
  assert(permissions.hasServiceAccess('Superuser'));
  assert(!permissions.hasAdministratorAccess('Operator'));
  assert(urls.every(url => url === 'http://127.0.0.1:8428/api/v1/auth/current'), 'Both permission routes must use the runtime API URL.');

  console.log('Portable frontend checks passed: standalone build, runtime settings, safe socket injection, atomic preferences, and Superuser-only UI permissions across all roles.');
}

main().catch(error => { console.error(error); process.exitCode = 1; }).finally(() => {
  global.fetch = originalFetch;
  for (const name of envNames) restoreEnv(name, originals[name]);
  fs.rmSync(temporary, { recursive: true, force: true });
});
