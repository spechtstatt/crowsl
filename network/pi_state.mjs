// Local-only Pi SDK inspection. Never request model output, refresh OAuth, or load extensions.
import { realpathSync, existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { pathToFileURL } from 'node:url';

export async function inspectPi({ settings, runtime }) {
  const provider = settings.getDefaultProvider();
  const model = settings.getDefaultModel();
  const configured = async (id) => Boolean(await runtime.checkAuth(id));
  if (provider) {
    if (!await configured(provider)) return { status: 'credentials_missing' };
  } else {
    let found = false;
    for (const item of runtime.getProviders()) {
      if (await configured(item.id)) { found = true; break; }
    }
    if (!found) return { status: 'credentials_missing' };
  }
  if (!provider || typeof model !== 'string' || !model.trim()) return { status: 'model_missing' };
  // Do not reject newer/dynamic models just because the offline catalog is stale.
  return { status: 'ready', model: `${provider}/${model}` };
}

export async function loadPi(binary) {
  let root = dirname(realpathSync(binary));
  while (!existsSync(join(root, 'package.json'))) {
    const parent = dirname(root);
    if (parent === root) throw new Error('Pi package not found');
    root = parent;
  }
  if (JSON.parse(readFileSync(join(root, 'package.json'), 'utf8')).name !== '@earendil-works/pi-coding-agent') {
    throw new Error('Unsupported Pi package');
  }
  const load = (file) => import(pathToFileURL(join(root, 'dist', file)).href);
  const [{ SettingsManager }, { ModelRuntime }, { ReadOnlyAuthStorage }] = await Promise.all([
    load('core/settings-manager.js'), load('core/model-runtime.js'), load('core/auth-storage.js'),
  ]);
  const runtime = await ModelRuntime.create({
    credentials: new ReadOnlyAuthStorage(), allowModelNetwork: false, refreshOnCreate: false,
  });
  // checkAuth inspects configuration, not token validity. No getAuth()/refresh().
  const settings = SettingsManager.create('/workspace');
  if (settings.drainErrors().length || runtime.getError()) throw new Error('Invalid Pi configuration');
  return { settings, runtime };
}

if (process.argv[1] === '-') {
  try {
    console.log(JSON.stringify(await inspectPi(await loadPi(process.argv[2]))));
  } catch {
    // SDK errors may contain credential values or user configuration. Do not print them.
    console.log(JSON.stringify({ status: 'unknown' }));
  }
}
