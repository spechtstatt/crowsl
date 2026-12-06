import { existsSync, writeFileSync } from 'node:fs';

// Prepare only the initial CroWSL workspace. Never rewrite an existing agent.
export async function preparePaperclip(api, instance, model, completed = false) {
  if (completed) return 'Paperclip setup retained (existing configuration unchanged).';
  const description = `CroWSL managed Pi workspace: ${instance}`;
  const companies = await api('GET', '/companies');
  let company = companies.find((item) => item.description === description);
  if (!company) {
    if (companies.length) return 'Existing Paperclip workspace retained; select the Pi local adapter for new agents.';
    company = await api('POST', '/companies', { name: instance, description });
  }
  if (company.status === 'archived' || company.status === 'paused') return 'Existing Paperclip workspace retained.';
  const agents = await api('GET', `/companies/${company.id}/agents`);
  if (agents.length) {
    // Recover only our own incomplete hire, e.g. interruption before approval.
    const pending = agents.find((item) => item.metadata?.crowslInitialAgent === true
      && item.status === 'pending_approval');
    if (pending) {
      const approvals = await api('GET', `/companies/${company.id}/approvals`);
      const approval = approvals.find((item) => item.status === 'pending'
        && item.type === 'hire_agent' && item.payload?.agentId === pending.id);
      if (!approval) throw new Error('Initial hire approval not found');
      await api('POST', `/approvals/${approval.id}/approve`, { decisionNote: 'CroWSL initial Pi setup' });
    }
    return 'Paperclip workspace retained (existing agents unchanged).';
  }
  const result = await api('POST', `/companies/${company.id}/agent-hires`, {
    name: 'Workspace agent', role: 'general', adapterType: 'pi_local', runner: 'legacy',
    adapterConfig: { command: 'pi', cwd: '/workspace', model },
    runtimeConfig: { heartbeat: { enabled: false, wakeOnDemand: true } },
    metadata: { crowslInitialAgent: true }, onboardingFirstAgent: true,
  });
  if (result.approval) {
    await api('POST', `/approvals/${result.approval.id}/approve`, { decisionNote: 'CroWSL initial Pi setup' });
  }
  return 'Paperclip prepared with the Pi local adapter and selected Pi model (provider access not verified).';
}

if (process.argv[1] === '-') {
  try {
    const api = async (method, path, body) => {
      const response = await fetch(`http://127.0.0.1:3100/api${path}`, {
        method, headers: { 'Content-Type': 'application/json', Origin: 'http://127.0.0.1:3100' },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
        signal: AbortSignal.timeout(5000), redirect: 'error',
      });
      if (!response.ok) throw new Error('Paperclip API request failed');
      return response.json();
    };
    // A receipt is not agent configuration: it prevents resurrecting deliberately
    // terminated agents or deleted companies on a later start. The caller holds flock.
    const receipt = '/paperclip/.crowsl-pi-prepared';
    const completed = existsSync(receipt);
    const message = await preparePaperclip(api, process.argv[3], process.argv[4], completed);
    if (!completed) writeFileSync(receipt, '', { flag: 'wx', mode: 0o600 });
    console.log(message);
  } catch {
    process.exitCode = 2;
  }
}
