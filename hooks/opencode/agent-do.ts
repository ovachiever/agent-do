// agent-do-opencode-plugin (managed by install.sh; do not edit an installed copy)
//
// agent-do in OpenCode 2.x. This file only translates: OpenCode's events go to
// the adapter (hooks/opencode/agent-do-opencode-hook.py), which runs agent-do's
// own hook scripts, and its answers come back as context, a refusal, or one
// continuation. An adapter that is missing, slow or broken answers nothing and
// the session goes on; the only error thrown into OpenCode is a refusal.
//
// Measured on OpenCode 2.5.1; hooks/opencode/README.md has the details.
import { Plugin } from "@opencode/plugin"
import { spawn } from "node:child_process"
import { homedir } from "node:os"
import { join } from "node:path"

// install.sh writes the installed adapter's path between these quotes.
const STAMPED_ADAPTER = ""
const ADAPTER = STAMPED_ADAPTER || join(homedir(), ".agent-do", "hooks", "opencode", "agent-do-opencode-hook.py")
const CONTRACT = "agent-do-opencode/1"
// The first call has no budget from the adapter yet. It reads one file, the
// process table and tmux, each bounded at two seconds by the adapter.
const CONTRACT_BUDGET_MS = 10_000

type Reply = { context?: string; deny?: string; continue?: string; hygieneContinuation?: boolean }
type Contract = {
  contract: string
  clear: string[]
  pin: { names: string[]; token_min_bytes: number }
  pane: Record<string, string> | null
  budgets_ms: Record<string, number>
}
type Root = {
  id: string
  cwd: string
  model: string
  started: boolean
  // What SessionStart said, for as long as the session runs, and what the
  // current turn's hooks said, until the next prompt.
  session: string[]
  turn: string[]
  // A turn is running, and Stop has not been reported for it.
  open: boolean
  // This turn runs because a Stop hook asked for it.
  continued: boolean
  hygieneContinues: number
  // Hook calls for one session run one after another, off OpenCode's path
  // until the next model step waits for them.
  tail: Promise<void>
}

function call(event: string, payload: unknown, budget: number): Promise<any> {
  return new Promise((resolve) => {
    let output = ""
    const child = spawn(ADAPTER, [event], { stdio: ["pipe", "pipe", "ignore"], detached: true })
    const timer = setTimeout(() => {
      try {
        if (child.pid) process.kill(-child.pid, "SIGKILL")
      } catch {}
      resolve({})
    }, budget)
    const finish = (answer: unknown) => {
      clearTimeout(timer)
      resolve(answer && typeof answer === "object" ? answer : {})
    }
    child.on("error", () => finish({}))
    child.stdin.on("error", () => {})
    child.stdout.on("data", (chunk) => (output += chunk))
    child.on("close", () => {
      try {
        finish(JSON.parse(output))
      } catch {
        finish({})
      }
    })
    child.stdin.end(JSON.stringify(payload))
  })
}

const modelLabel = (model: any): string => (model?.id ? (model.providerID ? `${model.providerID}/${model.id}` : model.id) : "")

export default Plugin.define({
  id: "agent-do",
  async setup(ctx: any) {
    const roots = new Map<string, Root>()
    const children = new Set<string>()

    let contract: Promise<Contract | undefined> | undefined
    const terms = () =>
      (contract ??= call("Contract", {}, CONTRACT_BUDGET_MS).then((answer) => {
        if (answer.contract === CONTRACT) return answer as Contract
        contract = undefined // not there yet; the next event asks again
        return undefined
      }))

    const ask = async (root: Root, event: string, extra: object = {}): Promise<Reply> => {
      const agreed = await terms()
      if (!agreed) return {}
      return call(event, { sessionID: root.id, cwd: root.cwd, model: root.model, ...extra }, agreed.budgets_ms[event])
    }

    // A subagent is a session with a parent. It is never the session of record.
    const rootOf = async (id: string | undefined): Promise<Root | undefined> => {
      if (!id || children.has(id)) return undefined
      const known = roots.get(id)
      if (known) return known
      const info = await ctx.session.get({ sessionID: id }).catch(() => undefined)
      if (!info) return undefined
      if (info.parentID) {
        children.add(id)
        return undefined
      }
      const found = roots.get(id) // another event may have registered it meanwhile
      if (found) return found
      const root: Root = {
        id,
        cwd: info.location?.directory ?? ctx.location.directory,
        model: modelLabel(info.model),
        started: false,
        session: [],
        turn: [],
        open: false,
        continued: false,
        hygieneContinues: 0,
        tail: Promise.resolve(),
      }
      roots.set(id, root)
      return root
    }

    const queue = (root: Root, work: () => Promise<void>) => (root.tail = root.tail.then(work).catch(() => {}))

    const start = (root: Root) => {
      if (root.started) return
      root.started = true
      queue(root, async () => {
        const { context } = await ask(root, "SessionStart")
        if (context) root.session.push(context)
      })
    }

    const settle = (id: string, outcome: string) => {
      const root = roots.get(id)
      if (!root?.open) return
      root.open = false
      const stopHookActive = root.continued
      queue(root, async () => {
        const reply = await ask(root, "Stop", { outcome, stopHookActive })
        if (reply.context) root.turn.push(reply.context)
        const reason = reply.continue
        const hygiene = reply.hygieneContinuation === true
        if (!reason || (hygiene ? root.hygieneContinues >= 2 : stopHookActive)) return
        if (root.open) {
          root.turn.push(reason) // a new turn is already running and will read it
          return
        }
        root.continued = true
        if (hygiene) root.hygieneContinues += 1
        await ctx.session.synthetic({ sessionID: root.id, text: reason, description: "agent-do" })
      })
    }

    await ctx.session.hook("prompt", async (event: any) => {
      const root = await rootOf(event.sessionID)
      if (!root) return
      start(root)
      root.open = true
      const prompt = event.prompt?.text ?? ""
      const hygieneFollowup = root.continued && prompt.startsWith("Hygiene gate (agent-do hygiene)")
      if (!hygieneFollowup) {
        root.continued = false
        root.hygieneContinues = 0
      }
      root.turn = []
      queue(root, async () => {
        const { context } = await ask(root, "UserPromptSubmit", { prompt: event.prompt?.text ?? "" })
        if (context) root.turn.push(context)
      })
    })

    // Before every model step. The system text is rebuilt each time and never
    // stored, so it is given again on each step and the history stays the user's.
    await ctx.session.hook("context", async (event: any) => {
      const root = await rootOf(event.sessionID)
      if (!root) return
      root.model = modelLabel(event.model) || root.model
      root.open = true
      start(root)
      await root.tail
      for (const text of [...root.session, ...root.turn]) event.system.push({ type: "text", text })
    })

    await ctx.tool.hook("execute.before", async (event: any) => {
      const root = await rootOf(event.sessionID)
      if (!root) return
      await root.tail
      const { deny, context } = await ask(root, "PreToolUse", { tool: event.tool, input: event.input })
      if (deny) throw new Error(deny)
      if (context) root.turn.push(context)
    })

    await ctx.tool.hook("execute.after", async (event: any) => {
      const root = await rootOf(event.sessionID)
      if (!root) return
      queue(root, async () => {
        const { context } = await ask(root, "PostToolUse", { tool: event.tool, input: event.input })
        if (context) root.turn.push(context)
      })
    })

    // Every shell OpenCode runs, the model's and the user's own (`!`). The
    // event does not say whose it is. OpenCode writes the model's session id
    // itself after this hook; a user's shell gets only what is set here, so it
    // is named when one root session is all it could belong to.
    await ctx.shell.hook("create.before", async (event: any) => {
      const only = roots.size === 1 ? [...roots.keys()][0] : undefined
      if (only) event.env.OPENCODE_SESSION_ID = only
      else delete event.env.OPENCODE_SESSION_ID
      const agreed = await terms()
      if (!agreed) return
      const [id, token] = agreed.pin.names.map((name) => (event.env[name] ?? "").trim())
      const pinned = Boolean(id) && Buffer.byteLength(token) >= agreed.pin.token_min_bytes
      for (const name of agreed.clear) if (!(pinned && agreed.pin.names.includes(name))) delete event.env[name]
      for (const name of ["TMUX", "TMUX_PANE"]) delete event.env[name]
      Object.assign(event.env, agreed.pane ?? {})
    })

    const events = new AbortController()
    void (async () => {
      for await (const event of ctx.event.subscribe({ signal: events.signal })) {
        const id = event.data?.sessionID
        if (!id) continue
        // One background service hosts many projects; each has its own copy of this plugin.
        if (event.type === "session.created" && event.location?.directory === ctx.location.directory) await rootOf(id)
        else if (event.type === "session.execution.succeeded" || event.type === "session.idle") settle(id, "succeeded")
        else if (event.type === "session.execution.failed") settle(id, "failed")
        else if (event.type === "session.execution.interrupted") settle(id, "interrupted")
        else if (event.type === "session.deleted") {
          const root = roots.get(id)
          children.delete(id)
          roots.delete(id)
          if (root?.started) queue(root, async () => void (await ask(root, "SessionEnd")))
        }
      }
    })().catch(() => {})

    return () => events.abort()
  },
})
