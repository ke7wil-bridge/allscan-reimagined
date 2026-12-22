// Issue #449: read-only AI companion protocol (V1 fixture).
// Pure logic only: no network, timers or listeners start unless runTurn() is
// called with the feature enabled. The browser mediates every tool call; the
// companion can only name an allowlisted read tool and never sees cookies,
// tokens, settings, raw AMI or shell access. See
// docs/issue-449-conversational-ai-agent-design.md.

export const AI_PROTOCOL_VERSION = 1

export const AI_LIMITS = {
  requestBytes: 2048,
  responseBytes: 16384,
  toolResultBytes: 8192,
  toolCallsPerTurn: 4,
  turnTimeoutMs: 30000,
  turnsPerMinute: 6,
  replyChars: 2000,
  userTextChars: 500,
  listItems: 25,
  stringChars: 64,
  audioSeconds: 30,
} as const

type FieldKind = 'string' | 'number' | 'boolean'
type ToolSpec = { list: boolean; fields: Record<string, FieldKind> }

// Every field exposed to the companion is listed here. Nothing else passes.
export const AI_TOOLS: Record<string, ToolSpec> = {
  node_identity: { list: false, fields: { node: 'string', callsign: 'string', description: 'string' } },
  connections: { list: true, fields: { node: 'string', callsign: 'string', direction: 'string', connectedSeconds: 'number' } },
  current_talker: { list: false, fields: { node: 'string', callsign: 'string', talking: 'boolean' } },
  recent_talkers: { list: true, fields: { node: 'string', callsign: 'string', secondsAgo: 'number' } },
  bridge_status: { list: true, fields: { name: 'string', state: 'string', clients: 'number' } },
}

export type AiToolName = keyof typeof AI_TOOLS
export type AiReadTool = (tool: string, signal: AbortSignal) => Promise<unknown>
export type AiCompanion = (message: unknown, signal: AbortSignal) => Promise<unknown>
export type AiTurnResult =
  | { state: 'ok'; text: string; toolCalls: string[] }
  | { state: 'disabled' | 'unavailable' | 'cancelled' | 'rejected' | 'rate_limited'; text: string; toolCalls: string[] }

const byteLength = (value: unknown) => new TextEncoder().encode(JSON.stringify(value) ?? '').length
const isPlain = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value)
// eslint-disable-next-line no-control-regex
const cleanText = (value: string, max: number) => value.replace(/[\u0000-\u001f\u007f-\u009f<>]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, max)

/** Validate a companion-supplied tool request. Returns the tool name or an error. */
export function validateToolRequest(raw: unknown): { ok: true; tool: string } | { ok: false; reason: string } {
  if (!isPlain(raw)) return { ok: false, reason: 'not an object' }
  if (byteLength(raw) > AI_LIMITS.requestBytes) return { ok: false, reason: 'too large' }
  const keys = Object.keys(raw).sort((a, b) => a.localeCompare(b)).join(',')
  if (keys !== 'tool,type,v') return { ok: false, reason: 'unexpected fields' }
  if (raw.v !== AI_PROTOCOL_VERSION || raw.type !== 'tool_request') return { ok: false, reason: 'wrong version or type' }
  if (typeof raw.tool !== 'string' || !Object.prototype.hasOwnProperty.call(AI_TOOLS, raw.tool)) return { ok: false, reason: 'unknown tool' }
  return { ok: true, tool: raw.tool }
}

/** Keep only allowlisted fields, bound sizes, and strip markup/control text. */
export function normalizeToolResult(tool: string, raw: unknown): unknown {
  const spec = AI_TOOLS[tool]
  if (!spec) throw new Error('unknown tool')
  const one = (item: unknown) => {
    const out: Record<string, string | number | boolean> = {}
    if (!isPlain(item)) return out
    for (const [field, kind] of Object.entries(spec.fields)) {
      const v = item[field]
      if (kind === 'string' && typeof v === 'string') out[field] = cleanText(v, AI_LIMITS.stringChars)
      else if (kind === 'number' && typeof v === 'number' && Number.isFinite(v)) out[field] = v
      else if (kind === 'boolean' && typeof v === 'boolean') out[field] = v
    }
    return out
  }
  const data = spec.list
    ? (Array.isArray(raw) ? raw : []).slice(0, AI_LIMITS.listItems).map(one)
    : one(raw)
  const result = { v: AI_PROTOCOL_VERSION, type: 'tool_result', tool, untrustedData: data }
  if (byteLength(result) > AI_LIMITS.toolResultBytes) throw new Error('tool result too large')
  return result
}

const PRIVATE_V4 = /^(10\.|127\.|192\.168\.|169\.254\.|172\.(1[6-9]|2\d|3[01])\.|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.)/

/** Companion URL must be operator-approved, exact-origin, and private-network only. */
export function validateCompanionUrl(raw: string, allowedOrigins: string[]): { ok: true; origin: string } | { ok: false; reason: string } {
  let url: URL
  try { url = new URL(raw) } catch { return { ok: false, reason: 'not a URL' } }
  if (url.username || url.password) return { ok: false, reason: 'credentials in URL' }
  const host = url.hostname.replace(/^\[|\]$/g, '')
  const loopback = host === 'localhost' || host === '::1' || host.startsWith('127.')
  if (url.protocol !== 'https:' && !(url.protocol === 'http:' && loopback)) return { ok: false, reason: 'https required' }
  const privateName = loopback || host.endsWith('.local') || host.endsWith('.ts.net') || host.endsWith('.lan') || PRIVATE_V4.test(host) || /^f[cd][0-9a-f]{2}:/i.test(host)
  if (!privateName) return { ok: false, reason: 'not a private-network host' }
  if (!allowedOrigins.includes(url.origin)) return { ok: false, reason: 'origin not approved' }
  return { ok: true, origin: url.origin }
}

export function createAiAgent(options: { enabled: boolean; companion: AiCompanion; readTool: AiReadTool; now?: () => number }) {
  const now = options.now ?? Date.now
  const turns: number[] = []
  return {
    async runTurn(userText: string, outer?: AbortSignal): Promise<AiTurnResult> {
      const calls: string[] = []
      const fail = (state: Exclude<AiTurnResult['state'], 'ok'>, text: string): AiTurnResult => ({ state, text, toolCalls: calls })
      if (!options.enabled) return fail('disabled', 'AI assistant is off.')
      const stamp = now()
      while (turns.length && stamp - turns[0] > 60000) turns.shift()
      if (turns.length >= AI_LIMITS.turnsPerMinute) return fail('rate_limited', 'Too many questions. Try again in a minute.')
      turns.push(stamp)
      const text = cleanText(userText, AI_LIMITS.userTextChars)
      if (!text) return fail('rejected', 'Type a question first.')
      const controller = new AbortController()
      const timer = setTimeout(() => controller.abort(new Error('timeout')), AI_LIMITS.turnTimeoutMs)
      const onOuter = () => controller.abort(new Error('cancelled'))
      outer?.addEventListener('abort', onOuter)
      try {
        let message: unknown = { v: AI_PROTOCOL_VERSION, type: 'turn', text, tools: Object.keys(AI_TOOLS) }
        for (let step = 0; step <= AI_LIMITS.toolCallsPerTurn; step++) {
          const response = await options.companion(message, controller.signal)
          if (byteLength(response) > AI_LIMITS.responseBytes) return fail('rejected', 'AI unavailable: oversized reply.')
          if (isPlain(response) && response.type === 'reply' && response.v === AI_PROTOCOL_VERSION && Object.keys(response).sort((a, b) => a.localeCompare(b)).join(',') === 'text,type,v' && typeof response.text === 'string') {
            return { state: 'ok', text: cleanText(response.text, AI_LIMITS.replyChars), toolCalls: calls }
          }
          const request = validateToolRequest(response)
          if (!request.ok) return fail('rejected', 'AI unavailable: unusable reply.')
          if (calls.length >= AI_LIMITS.toolCallsPerTurn) return fail('rejected', 'AI unavailable: too many tool requests.')
          calls.push(request.tool)
          message = normalizeToolResult(request.tool, await options.readTool(request.tool, controller.signal))
        }
        return fail('rejected', 'AI unavailable: too many tool requests.')
      } catch {
        return outer?.aborted ? fail('cancelled', 'Cancelled.') : fail('unavailable', 'AI unavailable.')
      } finally {
        clearTimeout(timer)
        outer?.removeEventListener('abort', onOuter)
      }
    },
  }
}
