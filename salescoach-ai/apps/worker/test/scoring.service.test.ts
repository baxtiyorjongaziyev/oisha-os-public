import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ScoringService } from '../src/services/scoring.service';
import { apiError, anthropic, card, completion, env, reply, transport } from './scoring.fixtures';

test('healthy Claude returns the schema-validated scorecard without fallback', async () => {
  const t = transport(reply(anthropic()));
  assert.deepEqual(await new ScoringService(env, t.fetcher).score('SYNTHETIC', 'uz', 0), card);
  assert.equal(t.calls.length, 1);
  assert.equal(t.calls[0]?.url, 'https://api.anthropic.com/v1/messages');
  assert.match(t.calls[0]?.body.messages[0].content, /Duration: 0min/);
  assert.doesNotMatch(t.calls[0]?.body.messages[0].content, /aggressive|empathetic|listenRatio/);
});

test('credit exhaustion HTTP 400 falls back immediately with no SDK retry', async () => {
  const t = transport(apiError(400, 'Your credit balance is too low to access the Anthropic API.'),
    reply(completion()));
  assert.deepEqual(await new ScoringService(env, t.fetcher).score('SYNTHETIC', 'uz'), card);
  assert.equal(t.calls.length, 2);
  assert.equal(t.calls[1]?.url, 'https://api.groq.com/openai/v1/chat/completions');
  assert.equal(t.calls[1]?.body.model, env.GROQ_TEXT_MODEL);
  assert.equal(t.calls[1]?.body.reasoning_effort, 'low');
  assert.equal(t.calls[1]?.headers.get('authorization'), 'Bearer synthetic-groq');
  assert.deepEqual(t.calls[1]?.body.messages, [
    { role: 'system', content: t.calls[0]?.body.system },
    t.calls[0]?.body.messages[0],
  ]);
});

for (const status of [401, 402, 403, 404, 408, 429, 500, 503, 529]) {
  test(`Claude HTTP ${status} advances once to the next provider`, async () => {
    const t = transport(apiError(status), reply(completion()));
    assert.deepEqual(await new ScoringService(env, t.fetcher).score('SYNTHETIC', 'ru'), card);
    assert.equal(t.calls.length, 2);
  });
}

test('network failure falls back without repeating the primary', async () => {
  const t = transport(new TypeError('synthetic disconnected'), reply(completion()));
  await new ScoringService(env, t.fetcher).score('SYNTHETIC', 'en');
  assert.equal(t.calls.length, 2);
});

test('timeout aborts the primary and then uses fallback', async () => {
  const t = transport((init) => new Promise<Response>((_resolve, reject) => {
    init.signal?.addEventListener('abort', () =>
      reject(new DOMException('synthetic abort', 'AbortError')), { once: true });
  }), reply(completion()));
  await new ScoringService({ ...env, SALESCOACH_SCORING_TIMEOUT_MS: '10' }, t.fetcher)
    .score('SYNTHETIC', 'uz');
  assert.equal(t.calls[0]?.signal?.aborted, true);
  assert.equal(t.calls.length, 2);
});

for (const language of ['uz', 'ru', 'en'] as const) {
  test(`Claude and Groq unavailable: Gemini receives the same ${language} prompt`, async () => {
    const t = transport(apiError(403), apiError(429), reply(completion()));
    assert.deepEqual(await new ScoringService(env, t.fetcher).score('SYNTHETIC TEXT', language, 60), card);
    assert.equal(t.calls.length, 3);
    assert.equal(t.calls[2]?.url,
      'https://generativelanguage.googleapis.com/v1beta/openai/chat/completions');
    assert.equal(t.calls[2]?.headers.get('authorization'), 'Bearer synthetic-gemini');
    assert.equal(t.calls[2]?.body.model, env.FREE_AI_GEMINI_MODEL);
    assert.deepEqual(t.calls[1]?.body.messages, t.calls[2]?.body.messages);
    assert.match(t.calls[2]?.body.messages[1].content, new RegExp(`Language: ${language.toUpperCase()}`));
    assert.equal(t.calls[2]?.body.max_tokens, 4096);
  });
}

test('missing Claude key does not prevent alternate-only scoring', async () => {
  const t = transport(reply(completion()));
  await new ScoringService({ ...env, ANTHROPIC_API_KEY: '' }, t.fetcher).score('SYNTHETIC', 'uz');
  assert.equal(t.calls.length, 1);
  assert.match(t.calls[0]?.url ?? '', /groq/);
});

test('unconfigured alternates are skipped; no model or key is invented', async () => {
  const t = transport(apiError(403), reply(completion()));
  await new ScoringService({ ...env, GROQ_TEXT_MODEL: '' }, t.fetcher).score('SYNTHETIC', 'uz');
  assert.equal(t.calls.length, 2);
  assert.match(t.calls[1]?.url ?? '', /googleapis/);
});

test('fallback requires explicit provider selection even when alternate keys exist', async () => {
  const { SALESCOACH_SCORING_PROVIDERS: _selected, ...defaultEnv } = env;
  const t = transport(apiError(403));
  await assert.rejects(new ScoringService(defaultEnv, t.fetcher).score('SYNTHETIC', 'uz'),
    /Scoring unavailable: anthropic:provider_unavailable/);
  assert.equal(t.calls.length, 1);
});

test('explicit alternate-only order is honored and duplicate names are removed', async () => {
  const t = transport(apiError(503), reply(completion()));
  await new ScoringService({ ...env, SALESCOACH_SCORING_PROVIDERS: ' groq,groq,gemini ' }, t.fetcher)
    .score('SYNTHETIC', 'uz');
  assert.equal(t.calls.length, 2);
  assert.match(t.calls[0]?.url ?? '', /groq/);
  assert.match(t.calls[1]?.url ?? '', /googleapis/);
});

for (const providers of ['', 'anthropic,unknown', ',,']) {
  test(`invalid provider configuration rejects before any request (${JSON.stringify(providers)})`, async () => {
    const t = transport();
    await assert.rejects(new ScoringService({ ...env, SALESCOACH_SCORING_PROVIDERS: providers }, t.fetcher)
      .score('SYNTHETIC', 'uz'), /Invalid scoring provider configuration/);
    assert.equal(t.calls.length, 0);
  });
}

test('ordinary HTTP 400 is not retried with another provider', async () => {
  const t = transport(apiError(400, 'Invalid request body'));
  await assert.rejects(new ScoringService(env, t.fetcher).score('SYNTHETIC', 'uz'),
    /anthropic:request_rejected/);
  assert.equal(t.calls.length, 1);
});

for (const text of ['', '{invalid', '{}', JSON.stringify({ ...card, overallScore: 101 }),
  JSON.stringify({ ...card, voiceAnalytics: { tone: 'aggressive', energy: 'high' } })]) {
  test(`invalid Claude response falls back (${text.slice(0, 15)})`, async () => {
    const t = transport(reply(anthropic(text)), reply(completion()));
    assert.deepEqual(await new ScoringService(env, t.fetcher).score('SYNTHETIC', 'uz'), card);
    assert.equal(t.calls.length, 2);
  });
}

test('invalid alternate scorecard is rejected before advancing to Gemini', async () => {
  const t = transport(apiError(403), reply(completion('{}')), reply(completion()));
  assert.deepEqual(await new ScoringService(env, t.fetcher).score('SYNTHETIC', 'uz'), card);
  assert.equal(t.calls.length, 3);
});

test('all invalid responses produce an error instead of an invented zero score', async () => {
  const t = transport(reply(anthropic('{}')), reply(completion('{}')), reply(completion('{}')));
  await assert.rejects(new ScoringService(env, t.fetcher).score('SYNTHETIC', 'uz'),
    /anthropic:invalid_response,groq:invalid_response,gemini:invalid_response/);
});

test('fenced valid JSON is accepted and zero values survive validation', async () => {
  const t = transport(reply(anthropic('  ```json\n' + JSON.stringify(card) + '\n```  ')));
  const result = await new ScoringService(env, t.fetcher).score('SYNTHETIC', 'uz');
  assert.equal(result.overallScore, 0);
  assert.equal(result.leadQualityScore, 0);
  assert.deepEqual(result.stageScores.map((s) => s.score), [0, 0, 0, 0, 0, 0]);
});

test('multiple Claude text blocks are joined before parsing', async () => {
  const text = JSON.stringify(card);
  const body = anthropic();
  body.content = [{ type: 'text', text: text.slice(0, 10) }, { type: 'text', text: text.slice(10) }];
  const t = transport(reply(body));
  assert.deepEqual(await new ScoringService(env, t.fetcher).score('SYNTHETIC', 'uz'), card);
});

test('truncated Claude response falls back even if its JSON parses', async () => {
  const t = transport(reply(anthropic(JSON.stringify(card), 'max_tokens')), reply(completion()));
  await new ScoringService(env, t.fetcher).score('SYNTHETIC', 'uz');
  assert.equal(t.calls.length, 2);
});

for (const reason of ['length', 'content_filter', 'tool_calls']) {
  test(`incomplete alternate response (${reason}) is never accepted`, async () => {
    const t = transport(apiError(403), reply(completion(JSON.stringify(card), reason)), reply(completion()));
    await new ScoringService(env, t.fetcher).score('SYNTHETIC', 'uz');
    assert.equal(t.calls.length, 3);
  });
}

test('terminal errors contain safe codes only, without provider payload or transcript', async () => {
  const marker = 'SYNTHETIC_PRIVATE_PAYLOAD';
  const t = transport(apiError(503, marker), apiError(503, marker), apiError(503, marker));
  await assert.rejects(new ScoringService(env, t.fetcher).score(marker, 'uz'), (error: Error) => {
    assert.equal(error.name, 'ScoringUnavailableError');
    assert.match(error.message, /Scoring unavailable:/);
    assert.doesNotMatch(JSON.stringify(error) + error.stack, /SYNTHETIC_PRIVATE|synthetic-anthropic/);
    assert.equal((error as Error & { cause?: unknown }).cause, undefined);
    return true;
  });
  assert.equal(t.calls.length, 3);
});

test('no configured credentials fails without outbound traffic or startup crash', async () => {
  const t = transport();
  const service = new ScoringService({}, t.fetcher);
  await assert.rejects(service.score('SYNTHETIC', 'uz'), /anthropic:not_configured/);
  assert.equal(t.calls.length, 0);
});

test('request state stays isolated during concurrent scoring', async () => {
  const respond = async (init: RequestInit) => {
    const body = JSON.parse(String(init.body));
    const text = body.messages.find((message: { role: string }) => message.role === 'user').content;
    const first = text.includes('SYNTHETIC FIRST');
    if (first && body.model === 'claude-sonnet-4-6') return apiError(403);
    const output = JSON.stringify({ ...card, summary: first ? 'FIRST' : 'SECOND' });
    return reply(body.model === 'claude-sonnet-4-6' ? anthropic(output) : completion(output));
  };
  const t = transport(respond, respond, respond);
  const scorer = new ScoringService(env, t.fetcher);
  const results = await Promise.all([
    scorer.score('SYNTHETIC FIRST', 'uz'),
    scorer.score('SYNTHETIC SECOND', 'ru'),
  ]);
  assert.deepEqual(results.map((result) => result.summary), ['FIRST', 'SECOND']);
  const fallback = t.calls.find((call) => call.url.includes('groq'));
  assert.match(fallback?.body.messages[1].content, /SYNTHETIC FIRST/);
  assert.doesNotMatch(fallback?.body.messages[1].content, /SYNTHETIC SECOND/);
  assert.equal(t.calls.length, 3);
});

test('deadline also bounds a response body that stalls after successful headers', async () => {
  const neverFinishes = new ReadableStream<Uint8Array>({ start() {} });
  const t = transport(new Response(neverFinishes, {
    status: 200, headers: { 'content-type': 'application/json' },
  }), reply(completion()));
  await new ScoringService({ ...env, SALESCOACH_SCORING_TIMEOUT_MS: '20' }, t.fetcher)
    .score('SYNTHETIC', 'uz');
  assert.equal(t.calls[0]?.signal?.aborted, true);
  assert.equal(t.calls.length, 2);
});

test('Groq timeout also advances to Gemini exactly once', async () => {
  const t = transport(apiError(403), (init) => new Promise<Response>((_resolve, reject) => {
    init.signal?.addEventListener('abort', () =>
      reject(new DOMException('synthetic abort', 'AbortError')), { once: true });
  }), reply(completion()));
  await new ScoringService({ ...env, SALESCOACH_SCORING_TIMEOUT_MS: '20' }, t.fetcher)
    .score('SYNTHETIC', 'uz');
  assert.equal(t.calls[1]?.signal?.aborted, true);
  assert.equal(t.calls.length, 3);
});

for (const timeout of ['', 'NaN', 'Infinity', '0', '-1', '60001', '1.5']) {
  test(`invalid timeout configuration rejects before traffic (${JSON.stringify(timeout)})`, async () => {
    const t = transport();
    await assert.rejects(new ScoringService({ ...env, SALESCOACH_SCORING_TIMEOUT_MS: timeout }, t.fetcher)
      .score('SYNTHETIC', 'uz'), /Invalid scoring timeout configuration/);
    assert.equal(t.calls.length, 0);
  });
}

test('missing Groq key skips it even with a model configured', async () => {
  const t = transport(apiError(403), reply(completion()));
  await new ScoringService({ ...env, GROQ_API_KEY: '' }, t.fetcher).score('SYNTHETIC', 'uz');
  assert.equal(t.calls.length, 2);
  assert.match(t.calls[1]?.url ?? '', /googleapis/);
});

test('malformed HTTP-success JSON falls back without leaking the raw body', async () => {
  const t = transport(new Response('SYNTHETIC_PRIVATE_INVALID_JSON', {
    status: 200, headers: { 'content-type': 'application/json' },
  }), reply(completion()));
  assert.deepEqual(await new ScoringService(env, t.fetcher).score('SYNTHETIC', 'uz'), card);
  assert.equal(t.calls.length, 2);
});

for (const payload of [null, {}, { stop_reason: 'end_turn', content: null }]) {
  test(`malformed Claude envelope is rejected (${JSON.stringify(payload)})`, async () => {
    const t = transport(reply(payload), reply(completion()));
    assert.deepEqual(await new ScoringService(env, t.fetcher).score('SYNTHETIC', 'uz'), card);
    assert.equal(t.calls.length, 2);
  });
}

for (const payload of [null, {}, { choices: [{ finish_reason: 'stop', message: null }] }]) {
  test(`malformed Groq envelope is rejected (${JSON.stringify(payload)})`, async () => {
    const t = transport(apiError(403), reply(payload), reply(completion()));
    assert.deepEqual(await new ScoringService(env, t.fetcher).score('SYNTHETIC', 'uz'), card);
    assert.equal(t.calls.length, 3);
  });
}
