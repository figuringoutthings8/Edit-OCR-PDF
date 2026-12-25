import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

test('Docker Compose frontend build defaults to its same-origin self-hosted API', async () => {
  const dockerfile = await readFile(new URL('../Dockerfile', import.meta.url), 'utf8');
  const selfHostedFlag = dockerfile.indexOf('ENV VITE_SELF_HOSTED_MODE=true');
  const buildCommand = dockerfile.indexOf('RUN npm run build');
  assert.notEqual(selfHostedFlag, -1);
  assert.ok(buildCommand > selfHostedFlag, 'the self-hosted flag must be set before Vite builds the frontend');
});
