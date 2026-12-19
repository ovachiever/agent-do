// agent-do-amp-plugin (managed by install.sh; do not edit an installed copy)
import type { PluginAPI } from '@ampcode/plugin'
import { spawn } from 'node:child_process'
import { homedir } from 'node:os'
import { join } from 'node:path'

export const description = 'Runs agent-do session identity, routing, and verification hooks for Amp threads'

const STAMPED_ADAPTER = ""
const ADAPTER = STAMPED_ADAPTER || join(homedir(), '.agent-do', 'hooks', 'amp', 'agent-do-amp-hook.py')
const CONTRACT = "agent-do-amp/1"
type Reply = { context?: string; deny?: string; continue?: string; hygieneContinuation?: boolean }
type Contract = {
  contract: string
  clear: string[]
  pin: { names: string[]; token_min_bytes: number }
  pane: Record<string, string> | null
  budgets_ms: Record<string, number>
}
type Thread = {
  session?: string
  pending: string[]
  tail: Promise<unknown>
  followup?: string
  continued: boolean
  hygiene: number
  inputs: Map<string, Record<string, unknown>>
}

function call(event: string, payload: unknown, budget: number): Promise<Reply & Partial<Contract>> {
  return new Promise((resolve) => {
    let output = ''
    let settled = false
    const child = spawn(ADAPTER, [event], { stdio: ['pipe', 'pipe', 'ignore'], detached: true })
    const finish = (answer: any) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      resolve(answer && typeof answer === 'object' && !Array.isArray(answer) ? answer : {})
    }
    const kill = () => {
      try { if (child.pid) process.kill(-child.pid, 'SIGKILL') } catch {}
      finish({})
    }
    const timer = setTimeout(kill, budget)
    child.on('error', () => finish({}))
    child.stdin.on('error', () => {})
    child.stdout.on('data', (chunk) => {
      output += chunk
      if (output.length > 1_048_576) kill()
    })
    child.on('close', (code) => {
      try { finish(code === 0 ? JSON.parse(output) : {}) } catch { finish({}) }
    })
    child.stdin.end(JSON.stringify(payload))
  })
}

const quote = (value: string) => "'" + value.replaceAll("'", "'\\''") + "'"

// Evaluate pins in the actual shell environment. No secret is copied into a
// tool argument, and the original command retains its stdin and exit status.
function exportsFor(id: string, terms: Contract): string {
  const [pinID, pinToken] = terms.pin.names
  const trim = (name: string) => `v=\${${name}-}; v=\${v#"\${v%%[![:space:]]*}"}; v=\${v%"\${v##*[![:space:]]}"}; printf %s "$v"`
  const clear = (pinned: boolean) => terms.clear
    .filter((name) => !(pinned && terms.pin.names.includes(name)))
    .map((name) => `export ${name}=''`).join('\n')
  return `if [ -n "$( ${trim(pinID)} )" ] && [ "$( ${trim(pinToken)} | wc -c )" -ge ${terms.pin.token_min_bytes} ]; then
${clear(true)}
export AGENT_DO_COORD_SESSION="\${${pinID}}"
else
${clear(false)}
export AGENT_DO_COORD_SESSION=${quote(id)}
fi
export AMP_THREAD_ID=${quote(id)}
export AGENT_DO_COORD_RUNTIME='amp' MANNA_OPERATOR='0'
export TMUX='' TMUX_PANE=''
`
}

export default function (amp: PluginAPI) {
  const threads = new Map<string, Thread>()
  const cwd = amp.system.workspaceRoot ? amp.helpers.filePathFromURI(amp.system.workspaceRoot) : ''
  let contract: Promise<Contract | undefined> | undefined
  const terms = () => contract ??= call('Contract', {}, 10_000).then((answer) => {
    const names = answer.clear
    if (answer.contract === CONTRACT && Array.isArray(names) && names.every((n) => /^[A-Z_][A-Z0-9_]*$/.test(n))
      && JSON.stringify(answer.pin?.names) === JSON.stringify(['MANNA_SESSION_ID', 'MANNA_SESSION_TOKEN'])
      && answer.pin?.token_min_bytes === 32
      && ['SessionStart', 'UserPromptSubmit', 'PreToolUse', 'PostToolUse', 'Stop'].every((e) => {
        const ms = answer.budgets_ms?.[e]
        return typeof ms === 'number' && Number.isFinite(ms) && ms > 0 && ms <= 120_000
      })) return answer as Contract
    contract = undefined
    return undefined
  })
  const root = (id: string) => {
    let state = threads.get(id)
    if (!state) {
      state = { pending: [], tail: Promise.resolve(), continued: false, hygiene: 0, inputs: new Map() }
      threads.set(id, state)
    }
    return state
  }
  const queue = <T>(state: Thread, work: () => Promise<T>): Promise<T> => {
    const next = state.tail.then(work)
    state.tail = next.catch(() => {})
    return next
  }
  const ask = async (id: string, event: string, extra = {}): Promise<Reply> => {
    const agreed = await terms()
    return agreed ? call(event, { sessionID: id, cwd, ...extra }, agreed.budgets_ms[event]) : {}
  }

  amp.on('session.start', async (event) => {
    const state = root(event.thread.id)
    await queue(state, async () => { state.session = (await ask(event.thread.id, 'SessionStart')).context })
  })
  amp.on('agent.start', async (event) => {
    const state = root(event.thread.id)
    return queue(state, async () => {
      const continuation = state.followup !== undefined && event.message === state.followup
      state.followup = undefined
      if (!continuation) { state.continued = false; state.hygiene = 0 }
      const reply = await ask(event.thread.id, 'UserPromptSubmit', { prompt: event.message })
      const content = [state.session, ...state.pending, reply.context].filter(Boolean).join('\n\n')
      state.session = undefined
      state.pending = []
      return content ? { message: { content, display: false } } : {}
    })
  })
  amp.on('tool.call', async (event) => {
    const state = root(event.thread.id)
    return queue(state, async () => {
      const shell = amp.helpers.shellCommandFromToolCall(event)
      const reply = await ask(event.thread.id, 'PreToolUse', { tool: event.tool, input: event.input })
      if (reply.deny) return { action: 'reject-and-continue' as const, message: reply.deny }
      state.inputs.set(event.toolUseID, event.input)
      if (reply.context) state.pending.push(reply.context)
      const agreed = await terms()
      if (shell && agreed) {
        // The current shell_command schema has command, workdir and timeout_ms,
        // with no env field. Bash uses cmd. Match the helper's command exactly.
        const key = ['command', 'cmd'].find((name) => event.input[name] === shell.command)
        if (key) return { action: 'modify' as const, input: { ...event.input, [key]: exportsFor(event.thread.id, agreed) + shell.command } }
      }
      return { action: 'allow' as const }
    })
  })
  amp.on('tool.result', async (event) => {
    const state = root(event.thread.id)
    await queue(state, async () => {
      const input = state.inputs.get(event.toolUseID) ?? event.input
      state.inputs.delete(event.toolUseID)
      const reply = await ask(event.thread.id, 'PostToolUse', { tool: event.tool, input })
      if (reply.context) state.pending.push(reply.context)
    })
  })
  amp.on('agent.end', async (event) => {
    const state = root(event.thread.id)
    return queue(state, async () => {
      const outcome = event.status === 'done' ? 'succeeded' : event.status === 'error' ? 'failed' : 'interrupted'
      const reply = await ask(event.thread.id, 'Stop', { outcome, stopHookActive: state.continued })
      if (reply.context) state.pending.push(reply.context)
      if (event.status !== 'done' || !reply.continue) return
      const hygiene = reply.hygieneContinuation === true
      if (hygiene ? state.hygiene >= 2 : state.continued) return
      state.continued = true
      if (hygiene) state.hygiene += 1
      state.followup = reply.continue
      return { action: 'continue' as const, userMessage: reply.continue, maxContinuations: 3 }
    })
  })
}
