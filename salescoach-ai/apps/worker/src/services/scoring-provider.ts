import Anthropic from '@anthropic-ai/sdk';
import { z } from 'zod';

const completionSchema = z.object({
  choices: z.array(z.object({
    finish_reason: z.literal('stop'),
    message: z.object({ content: z.string() }),
  })).min(1),
});
const retiredModel = z.object({ error: z.object({ code: z.literal('model_decommissioned') }) });

export type ScoringEnvironment = Readonly<Record<string, string | undefined>>;
export type Provider = 'anthropic' | 'groq' | 'gemini';
type FailureCode = 'not_configured' | 'invalid_response' | 'provider_unavailable' | 'request_rejected';

export class InvalidScoringResponse extends Error {
  constructor() { super('Invalid scoring response'); }
}

class ProviderNotConfigured extends Error {}
class ProviderUnavailable extends Error {}

export class ScoringUnavailableError extends Error {
  constructor(failures: string[]) {
    super('Scoring unavailable: ' + failures.join(','));
    this.name = 'ScoringUnavailableError';
  }
}

export function scoringConfig(env: ScoringEnvironment): { providers: Provider[]; timeout: number } {
  // Alternate providers require explicit selection: merely finding a key is not consent.
  const providers = (env.SALESCOACH_SCORING_PROVIDERS ?? 'anthropic')
    .split(',').map((value) => value.trim());
  if (providers.some((value) => !['anthropic', 'groq', 'gemini'].includes(value))) {
    throw new Error('Invalid scoring provider configuration');
  }
  const timeout = Number(env.SALESCOACH_SCORING_TIMEOUT_MS ?? '15000');
  if (!Number.isInteger(timeout) || timeout < 1 || timeout > 60000) {
    throw new Error('Invalid scoring timeout configuration');
  }
  return { providers: [...new Set(providers)] as Provider[], timeout };
}

export function scoringFailure(error: unknown): FailureCode {
  if (error instanceof ProviderNotConfigured) return 'not_configured';
  if (error instanceof ProviderUnavailable) return 'provider_unavailable';
  if (error instanceof InvalidScoringResponse || error instanceof SyntaxError) return 'invalid_response';
  if (error instanceof Anthropic.APIConnectionError ||
      (error instanceof TypeError && /^(terminated|fetch failed|network error)$/i.test(error.message))) {
    return 'provider_unavailable';
  }
  if (error instanceof Anthropic.APIError) {
    const status = error.status ?? 0;
    // Anthropic reports exhausted prepaid credits as 400, unlike rate limits (429).
    const exhausted = status === 400 &&
      /credit balance.*too low|insufficient.*credit|out of.*credit|credit.*exhausted/i.test(error.message);
    if (exhausted || unavailableStatus(status)) {
      return 'provider_unavailable';
    }
  }
  // Programming errors and ordinary invalid requests must not fan out to more providers.
  return 'request_rejected';
}

function unavailableStatus(status: number) {
  return [401, 402, 403, 404, 408, 429].includes(status) || status >= 500;
}

const ALTERNATES = {
  groq: {
    baseURL: 'https://api.groq.com/openai/v1',
    key: 'GROQ_API_KEY', model: 'GROQ_TEXT_MODEL',
  },
  gemini: {
    baseURL: 'https://generativelanguage.googleapis.com/v1beta/openai',
    key: 'GEMINI_API_KEY', model: 'FREE_AI_GEMINI_MODEL',
  },
} as const;

export function validateScoringProviders(env: ScoringEnvironment) {
  const { providers } = scoringConfig(env);
  const configured = providers.filter((name) => {
    if (name === 'anthropic') return Boolean(env.ANTHROPIC_API_KEY?.trim());
    const spec = ALTERNATES[name];
    return Boolean(env[spec.key]?.trim() && env[spec.model]?.trim());
  });
  if (!configured.length) throw new Error('No configured scoring provider');
  return configured;
}

/** TypeScript adapter for the provider contracts used by Oisha's Python free_ai_router. */
export class ScoringProvider {
  constructor(
    private readonly env: ScoringEnvironment,
    private readonly fetcher: typeof fetch,
    private readonly timeout: number,
  ) {}

  async generate(provider: Provider, system: string, prompt: string): Promise<string> {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const deadline = new Promise<never>((_resolve, reject) => {
      timer = setTimeout(() => {
        reject(new ProviderUnavailable());
        controller.abort();
      }, this.timeout);
    });
    try {
      const request = provider === 'anthropic'
        ? this.anthropic(system, prompt, controller.signal)
        : this.alternate(provider, system, prompt, controller.signal);
      // Cover response-body decoding too; SDK fetch timeouts can end at response headers.
      return await Promise.race([request, deadline]);
    } finally {
      clearTimeout(timer);
    }
  }

  private async anthropic(system: string, prompt: string, signal: AbortSignal): Promise<string> {
    const apiKey = this.env.ANTHROPIC_API_KEY?.trim();
    if (!apiKey) throw new ProviderNotConfigured();
    const client = new Anthropic({
      apiKey, authToken: null, baseURL: 'https://api.anthropic.com',
      maxRetries: 0, timeout: this.timeout, fetch: this.fetcher,
      logLevel: 'off', openTelemetry: false, fetchOptions: { redirect: 'error' },
    });
    const message = await client.messages.create({
      model: 'claude-sonnet-4-6', max_tokens: 4096, system,
      messages: [{ role: 'user', content: prompt }],
    }, { signal });
    if (message?.stop_reason !== 'end_turn' || !Array.isArray(message.content)) {
      throw new InvalidScoringResponse();
    }
    return message.content.map((block) =>
      block?.type === 'text' && typeof block.text === 'string' ? block.text : '').join('');
  }

  private async alternate(
    provider: 'groq' | 'gemini', system: string, prompt: string, signal: AbortSignal,
  ): Promise<string> {
    const spec = ALTERNATES[provider];
    const apiKey = this.env[spec.key]?.trim();
    const model = this.env[spec.model]?.trim();
    if (!apiKey || !model) throw new ProviderNotConfigured();
    // Native fetch avoids the legacy client's global DEBUG dumps of transcripts.
    let response: Response;
    try {
      response = await this.fetcher(spec.baseURL + '/chat/completions', {
        method: 'POST', redirect: 'error', signal,
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${apiKey}` },
        body: JSON.stringify({
          model, max_tokens: 4096, temperature: 0.3,
          ...(provider === 'groq' && model.includes('gpt-oss') ? { reasoning_effort: 'low' } : {}),
          messages: [{ role: 'system', content: system }, { role: 'user', content: prompt }],
        }),
      });
    } catch {
      throw new ProviderUnavailable();
    }
    if (!response.ok) {
      if (unavailableStatus(response.status)) throw new ProviderUnavailable();
      if (response.status === 400) {
        const body = await response.json().catch(() => null);
        if (retiredModel.safeParse(body).success) throw new ProviderUnavailable();
      }
      throw new Error('Scoring request rejected');
    }
    const data = await response.json().catch(() => { throw new InvalidScoringResponse(); });
    const parsed = completionSchema.safeParse(data);
    if (!parsed.success) throw new InvalidScoringResponse();
    return parsed.data.choices[0]!.message.content;
  }
}
