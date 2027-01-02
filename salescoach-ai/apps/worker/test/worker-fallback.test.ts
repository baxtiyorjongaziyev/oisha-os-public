import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ScoringService } from '../src/services/scoring.service';
import { ObjectionService } from '../src/services/objection.service';
import { validateScoringProviders } from '../src/services/scoring-provider';
import { apiError, card, completion, env, reply, transport } from './scoring.fixtures';

test('startup requires at least one complete selected configuration', () => {
  assert.doesNotThrow(() => validateScoringProviders({ ...env, ANTHROPIC_API_KEY: '' }));
  assert.throws(() => validateScoringProviders({ ...env, SALESCOACH_SCORING_PROVIDERS: 'groq',
    GROQ_API_KEY: '  ' }), /No configured scoring provider/);
  assert.throws(() => validateScoringProviders({ ...env, SALESCOACH_SCORING_PROVIDERS: 'gemini',
    FREE_AI_GEMINI_MODEL: ' ' }), /No configured scoring provider/);
  assert.throws(() => validateScoringProviders({}), /No configured scoring provider/);
});

test('on fallback, objection analysis stays local and does not call Claude again', async () => {
  const t = transport(apiError(402), reply(completion()));
  const scorer = new ScoringService(env, t.fetcher);
  const { provider, result } = await scorer.scoreWithProvider('SYNTHETIC', 'uz');
  assert.equal(provider, 'groq');
  assert.deepEqual(result, card);
  const service = new ObjectionService(env, t.fetcher);
  const report = await service.analyze('synthetic-id', 'SYNTHETIC',
    [{ speaker: 'customer', text: "Juda qimmat", start: 2 }], 'uz', provider);
  assert.equal(report.objectionsByType.price_high, 1);
  assert.equal(t.calls.length, 2);
});

test('alternate-only startup and objections need no Claude key', async () => {
  const alternate = { ...env, SALESCOACH_SCORING_PROVIDERS: 'gemini', ANTHROPIC_API_KEY: '' };
  const t = transport(reply(completion()));
  const { provider } = await new ScoringService(alternate, t.fetcher).scoreWithProvider('SYNTHETIC', 'en');
  await new ObjectionService(alternate, t.fetcher).analyze('synthetic-id', 'SYNTHETIC', [], 'en', provider);
  assert.equal(provider, 'gemini');
  assert.equal(t.calls.length, 1);
});

for (const selected of ['anthropic,gemini', 'groq,gemini']) {
  test('interrupted HTTP 200 body falls back from ' + selected, async () => {
    const body = new ReadableStream<Uint8Array>({ start(c) { c.error(new TypeError('terminated')); } });
    const t = transport(new Response(body, { headers: { 'content-type': 'application/json' } }),
      reply(completion()));
    const service = new ScoringService({ ...env, SALESCOACH_SCORING_PROVIDERS: selected }, t.fetcher);
    assert.deepEqual(await service.score('SYNTHETIC', 'ru'), card);
    assert.equal(t.calls.length, 2);
  });
}

test('retired Groq model does not block the next selected provider', async () => {
  const t = transport(reply({ error: { code: 'model_decommissioned' } }, 400), reply(completion()));
  const service = new ScoringService({ ...env, SALESCOACH_SCORING_PROVIDERS: 'groq,gemini' }, t.fetcher);
  assert.deepEqual(await service.score('SYNTHETIC', 'en'), card);
  assert.equal(t.calls.length, 2);
});

test('primary success still supports the optional objection analysis', async () => {
  const t = transport(reply({ content: [{ type: 'text', text: '[]' }] }));
  const report = await new ObjectionService(env, t.fetcher)
    .analyze('synthetic-id', 'SYNTHETIC', [], 'en', 'anthropic');
  assert.equal(report.totalObjections, 0);
  assert.equal(t.calls.length, 1);
  assert.equal(t.calls[0]?.url, 'https://api.anthropic.com/v1/messages');
});

test('allowlist excludes Claude even when a key is present', async () => {
  const t = transport();
  const service = new ObjectionService({ ...env, SALESCOACH_SCORING_PROVIDERS: 'groq' }, t.fetcher);
  await service.analyze('synthetic-id', 'SYNTHETIC', [], 'uz');
  assert.equal(t.calls.length, 0);
});
