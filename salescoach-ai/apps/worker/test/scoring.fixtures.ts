import assert from 'node:assert/strict';
import type { LLMScorecardOutput } from '@salescoach/shared-types';

// Synthetic fixtures only. No customer recordings, credentials or external traffic.
globalThis.fetch = async () => { throw new Error('External network disabled in scoring tests'); };

export const card: LLMScorecardOutput = {
  overallScore: 0,
  stageScores: [
    'opening', 'need_discovery', 'value_presentation',
    'objection_handling', 'closing', 'rapport_building',
  ].map((stage) => ({ stage, score: 0, reasoning: 'Synthetic test evidence' })),
  voiceAnalytics: { tone: 'neutral', energy: 'low' },
  summary: 'Synthetic call only',
  goodPoints: [], improvementPoints: [], recommendedPhrase: 'Synthetic next question',
  nextStepCommitments: { manager: [], customer: [] },
  riskFlags: ['no_next_step'], leadQualityScore: 0, predictedOutcome: 'follow_up',
  objections: [],
};

export const env = {
  ANTHROPIC_API_KEY: 'synthetic-anthropic',
  GROQ_API_KEY: 'synthetic-groq',
  GROQ_TEXT_MODEL: 'openai/gpt-oss-120b',
  GEMINI_API_KEY: 'synthetic-gemini',
  FREE_AI_GEMINI_MODEL: 'synthetic-gemini-model',
  SALESCOACH_SCORING_PROVIDERS: 'anthropic,groq,gemini',
};

export const anthropic = (text = JSON.stringify(card), stopReason = 'end_turn') => ({
  id: 'synthetic-message', type: 'message', role: 'assistant', model: 'synthetic-model',
  content: [{ type: 'text', text }], stop_reason: stopReason, stop_sequence: null,
  usage: { input_tokens: 1, output_tokens: 1 },
});
export const completion = (text = JSON.stringify(card), finishReason = 'stop') => ({
  id: 'synthetic-completion', object: 'chat.completion', created: 0, model: 'synthetic-model',
  choices: [{ index: 0, message: { role: 'assistant', content: text }, finish_reason: finishReason }],
});
export const reply = (body: unknown, status = 200): Response => new Response(JSON.stringify(body), {
  status, headers: { 'content-type': 'application/json' },
});
export const apiError = (status: number, message = 'Synthetic provider failure'): Response =>
  reply({ error: { type: 'invalid_request_error', message } }, status);

export function transport(...steps: Array<Response | Error | ((init: RequestInit) => Promise<Response>)>) {
  const calls: Array<{ url: string; body: any; headers: Headers; signal: AbortSignal | null }> = [];
  const fetcher: typeof fetch = async (input, init = {}) => {
    const url = input instanceof Request ? input.url : String(input);
    calls.push({
      url, body: JSON.parse(String(init.body)), headers: new Headers(init.headers),
      signal: init.signal ?? null,
    });
    const step = steps.shift();
    assert.ok(step, 'Unexpected outbound request');
    if (step instanceof Error) throw step;
    return typeof step === 'function' ? step(init) : step;
  };
  return { calls, fetcher };
}
