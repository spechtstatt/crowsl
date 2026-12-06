import test from 'node:test';
import assert from 'node:assert/strict';
import { inspectPi } from '../network/pi_state.mjs';
import { preparePaperclip } from '../network/paperclip_setup.mjs';

function pi(provider, model, authenticated = []) {
  const calls = [];
  return { calls, settings: { getDefaultProvider: () => provider, getDefaultModel: () => model },
    runtime: { getProviders: () => [{ id: 'github-copilot' }, { id: 'other' }],
      checkAuth: async (id) => { calls.push(id); return authenticated.includes(id); },
      getModel: () => { throw new Error('Offline catalog must not gate selected models'); } } };
}

test('selected provider is checked, unrelated credentials cannot satisfy it', async () => {
  const fixture = pi('github-copilot', 'valid', ['other']);
  assert.deepEqual(await inspectPi(fixture), { status: 'credentials_missing' });
  assert.deepEqual(fixture.calls, ['github-copilot']);
});
test('credentials and model are separate prerequisites', async () => {
  for (const model of [undefined, '']) {
    assert.deepEqual(await inspectPi(pi('github-copilot', model, ['github-copilot'])), { status: 'model_missing' });
  }
  assert.deepEqual(await inspectPi(pi(undefined, undefined)), { status: 'credentials_missing' });
  assert.deepEqual(await inspectPi(pi(undefined, undefined, ['other'])), { status: 'model_missing' });
  assert.deepEqual(await inspectPi(pi('github-copilot', 'valid', ['github-copilot'])), {
    status: 'ready', model: 'github-copilot/valid',
  });
});
test('explicit dynamic models do not depend on the static catalog', async () => {
  assert.deepEqual(await inspectPi(pi('github-copilot', 'new-dynamic-model', ['github-copilot'])), {
    status: 'ready', model: 'github-copilot/new-dynamic-model',
  });
});
test('inspection errors are not converted into missing credentials', async () => {
  const fixture = pi('github-copilot', 'valid');
  fixture.runtime.checkAuth = async () => { throw new Error('bad config'); };
  await assert.rejects(inspectPi(fixture));
});

function paperclip(companies = [], agents = [], approvals = []) {
  const calls = [];
  return { companies, agents, approvals, calls, api: async (method, path, body) => {
    calls.push({ method, path, body });
    if (method === 'GET' && path === '/companies') return companies;
    if (method === 'POST' && path === '/companies') {
      const company = { ...body, id: 'company' }; companies.push(company); return company;
    }
    if (method === 'GET' && path.endsWith('/agents')) return agents;
    if (method === 'GET' && path.endsWith('/approvals')) return approvals;
    if (method === 'POST' && path.endsWith('/agent-hires')) {
      const agent = { ...body, id: 'agent', status: 'pending_approval' };
      const approval = { id: 'approval', type: 'hire_agent', status: 'pending', payload: { agentId: agent.id } };
      agents.push(agent); approvals.push(approval); return { agent, approval };
    }
    if (method === 'POST' && path === '/approvals/approval/approve') {
      agents[0].status = 'idle'; approvals[0].status = 'approved'; return approvals[0];
    }
    throw new Error(`${method} ${path}`);
  } };
}
test('fresh Paperclip gets Pi local, legacy runner, explicit model, no automatic heartbeat', async () => {
  const fixture = paperclip();
  await preparePaperclip(fixture.api, 'dev', 'github-copilot/valid');
  assert.equal(fixture.companies.length, 1);
  assert.equal(fixture.agents.length, 1);
  const agent = fixture.agents[0];
  assert.equal(agent.adapterType, 'pi_local');
  assert.equal(agent.runner, 'legacy');
  assert.deepEqual(agent.adapterConfig, { command: 'pi', cwd: '/workspace', model: 'github-copilot/valid' });
  assert.deepEqual(agent.runtimeConfig, { heartbeat: { enabled: false, wakeOnDemand: true } });
  assert.equal(agent.status, 'idle');
  fixture.calls.length = 0;
  await preparePaperclip(fixture.api, 'dev', 'other/new-model');
  assert.equal(fixture.calls.filter((call) => call.method !== 'GET').length, 0);
  assert.equal(agent.adapterConfig.model, 'github-copilot/valid');
});
test('completed provisioning never resurrects deleted companies or terminated agents', async () => {
  const fixture = paperclip();
  await preparePaperclip(fixture.api, 'dev', 'github-copilot/valid', true);
  assert.equal(fixture.calls.length, 0);
});
test('archived managed company is not provisioned', async () => {
  const fixture = paperclip([{ id: 'company', status: 'archived', description: 'CroWSL managed Pi workspace: dev' }]);
  await preparePaperclip(fixture.api, 'dev', 'github-copilot/valid');
  assert.equal(fixture.calls.length, 1);
});
test('existing user companies and agents are never converted', async () => {
  const fixture = paperclip([{ id: 'existing', name: 'Existing' }]);
  await preparePaperclip(fixture.api, 'dev', 'github-copilot/valid');
  assert.equal(fixture.calls.length, 1);
});
test('interrupted bootstrap recovers company creation and pending approval', async () => {
  const fixture = paperclip([{ id: 'company', description: 'CroWSL managed Pi workspace: dev' }]);
  const api = fixture.api;
  let fail = true;
  fixture.api = async (...args) => {
    if (fail && args[1].endsWith('/approve')) { fail = false; throw new Error('interrupted'); }
    return api(...args);
  };
  await assert.rejects(preparePaperclip(fixture.api, 'dev', 'github-copilot/valid'));
  await preparePaperclip(fixture.api, 'dev', 'github-copilot/valid');
  assert.equal(fixture.companies.length, 1);
  assert.equal(fixture.agents.length, 1);
  assert.equal(fixture.agents[0].status, 'idle');
});
