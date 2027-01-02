import { LLMScorecardOutput, LLMScorecardOutputSchema } from '../../../../packages/shared-types/src/scorecard';
import {
  InvalidScoringResponse, scoringConfig, scoringFailure, ScoringProvider,
  ScoringUnavailableError, type ScoringEnvironment, type Provider,
} from './scoring-provider';

const SYSTEM_PROMPT = `You are SalesCoach AI — an expert sales call analyst specializing in
Central Asian markets (Uzbekistan, Russia, CIS). You understand Uzbek and Russian sales culture:
relationship-building (ishonch/doverie), face-saving, authority-based decisions, and price sensitivity.

Analyze the provided call transcript and return a detailed JSON scorecard.
All scores 0-100. Be specific, actionable, and culturally aware.
Respond ONLY with valid JSON — no markdown, no preamble, no explanation.`;

const buildUserPrompt = (
  transcript: string,
  language: 'uz' | 'ru' | 'en',
  durationSec?: number,
) => {
  const langHint = {
    uz: "Uzbek market — relationship-first culture, price sensitivity common, authority matters",
    ru: "Russian-speaking market — formal tone preferred, written confirmation important",
    en: "International market — direct communication, ROI-focused",
  }[language];

  return `Language: ${language.toUpperCase()} | Market context: ${langHint}
Duration: ${durationSec === undefined ? 'unknown' : `${Math.round(durationSec / 60)}min`}

TRANSCRIPT:
${transcript}

Return JSON exactly matching this schema:
{
  "overallScore": number (0-100),
  "stageScores": [
    { "stage": "opening", "score": number, "reasoning": "..." },
    { "stage": "need_discovery", "score": number, "reasoning": "..." },
    { "stage": "value_presentation", "score": number, "reasoning": "..." },
    { "stage": "objection_handling", "score": number, "reasoning": "..." },
    { "stage": "closing", "score": number, "reasoning": "..." },
    { "stage": "rapport_building", "score": number, "reasoning": "..." }
  ],
  "voiceAnalytics": {
    "tone": "confident" | "hesitant" | "neutral",
    "energy": "high" | "medium" | "low"
  },
  "summary": "2-3 sentence summary of what happened in the call",
  "goodPoints": [
    "Specific thing manager did well with example from transcript"
  ],
  "improvementPoints": [
    "Specific thing to improve with exact moment from transcript"
  ],
  "recommendedPhrase": "One exact phrase the manager could use next time for the key missed opportunity",
  "nextStepCommitments": {
    "manager": ["Specific action manager committed to"],
    "customer": ["Specific action customer committed to (if any)"]
  },
  "riskFlags": [
    "price_objection_unhandled" | "competitor_mentioned" | "no_next_step" | "negative_sentiment" |
    "authority_issue" | "call_too_short" | "rushed_close" | "rapport_missing" | "value_not_communicated"
  ],
  "leadQualityScore": number (0-100, how qualified is this lead based on the conversation),
  "predictedOutcome": "sale" | "follow_up" | "lost" | "nurture",
  "objections": [
    { "type": "price|trust|timing|competition|legal|budget|authority", "handled": boolean, "quality": "excellent|good|poor" }
  ]
}`;
};

export class ScoringService {
  constructor(
    private readonly env: ScoringEnvironment = process.env,
    private readonly fetcher: typeof fetch = fetch,
  ) {}

  async score(
    transcript: string,
    language: 'uz' | 'ru' | 'en',
    durationSec?: number,
  ): Promise<LLMScorecardOutput> {
    return (await this.scoreWithProvider(transcript, language, durationSec)).result;
  }

  async scoreWithProvider(
    transcript: string,
    language: 'uz' | 'ru' | 'en',
    durationSec?: number,
  ): Promise<{ provider: Provider; result: LLMScorecardOutput }> {
    const { providers, timeout } = scoringConfig(this.env);
    const adapter = new ScoringProvider(this.env, this.fetcher, timeout);
    const prompt = buildUserPrompt(transcript, language, durationSec);
    const failures: string[] = [];
    for (const provider of providers) {
      try {
        const text = await adapter.generate(provider, SYSTEM_PROMPT, prompt);
        return { provider, result: parseScorecard(text) };
      } catch (error) {
        const code = scoringFailure(error);
        failures.push(`${provider}:${code}`);
        if (code === 'request_rejected') break;
      }
    }
    // Worker persists err.message and logs it: never attach SDK payloads or Zod input.
    throw new ScoringUnavailableError(failures);
  }
}

function parseScorecard(text: string): LLMScorecardOutput {
  const clean = text.trim().replace(/^```(?:json)?\s*([\s\S]*?)\s*```$/i, '$1');
  try {
    return LLMScorecardOutputSchema.parse(JSON.parse(clean));
  } catch {
    throw new InvalidScoringResponse();
  }
}
