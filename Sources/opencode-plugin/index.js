// OpenCode v2 server plugin. Only the conversation belonging to this tab reports to its bridge.
import { spawn } from "node:child_process"
import { readFile } from "node:fs/promises"
import { State } from "./generated_states.js"

const types = ["session.inbox.enqueued", "session.execution.started", "session.step.started",
  "session.text.ended", "session.execution.succeeded", "session.execution.failed",
  "session.execution.interrupted", "permission.asked", "permission.replied",
  "form.created", "form.replied", "form.cancelled", "session.compaction.ended"]

export default {
  id: "meridian-workstream",
  async setup(ctx) {
    const { MERIDIAN_OC_SESSION: session, MERIDIAN_TERMINAL: terminal, MERIDIAN_OC_BRIDGE: bridge,
      MERIDIAN_OC_LAUNCH: launch, MERIDIAN_OC_PYTHON: python,
      MERIDIAN_OC_RULES: rulesFile } = process.env
    if (!session || !terminal || !bridge || !launch || !python) return

    // Apply the same Linear key gate to commands run by the agent, including commands in child sessions.
    await ctx.shell.hook("create.before", event => {
      if (/local\.meridian\.linear|linear-(?:ask|share)/i.test(event.command.replace(/[\\'"\x60\s]/g, ""))) {
        event.command = "echo 'Meridian holds commands that use its Linear key. Draft the change for the owner.' >&2; exit 1"
      }
    })

    const controller = new AbortController()
    async function call(action, message, timeout) {
      return await new Promise((resolve, reject) => {
        const child = spawn(python, [bridge, action, terminal, session, launch], { stdio: ["pipe", "pipe", "inherit"], timeout })
        let output = ""
        child.on("error", reject)
        child.stdin.on("error", reject)
        child.stdout.on("data", data => { output += data })
        child.on("close", code => code === 0 ? resolve(output) : reject(new Error("Meridian bridge exited " + code)))
        child.stdin.end(JSON.stringify(message))
      })
    }
    const report = (state, detail, extra) => call("opencode-event", { state, detail, ...extra })

    // Standing rules with a scope, each once per conversation. Without one, no call starts a bridge process.
    async function rules(message) {
      const file = rulesFile ? await readFile(rulesFile, "utf8").catch(() => "") : ""
      return file.includes("<!-- meridian-scope:") ? JSON.parse(await call("opencode-rules", message, 20000)).text : ""
    }
    // A failure here only leaves the rule out; it never costs the tool result or the activity reports.
    const optional = work => work.catch(error => { console.error("Meridian could not apply its scoped rules", error) })
    if (typeof ctx.tool?.hook === "function") await optional(ctx.tool.hook("execute.after", async event => {
      if (event.status !== "completed") return
      const text = await optional(rules({ session: event.sessionID, input: event.input, cwd: process.cwd() }))
      if (!text) return
      const content = event.result.content ?? []
      event.result = { ...event.result, content: typeof content === "string" ? content + "\n\n" + text
        : [...content, { type: "text", text }] }
    }))
    async function finish(reply) {
      // The bridge recognizes a handoff; this only spares every other reply a second process. Without a way to send
      // the rules the review goes ahead: the reviewers read them too.
      if (reply.includes("<!-- meridian-review") && typeof ctx.session?.synthetic === "function") {
        try {
          const text = await rules({ handoff: reply })
          if (text) {
            await ctx.session.synthetic({ sessionID: session, text, description: "Project handoff rules" })
            await optional(rules({ delivered: true }))
            return await report(State.WORKING, "Checking the project's handoff rules.")
          }
        } catch (error) {
          // No review starts without them, and the bridge keeps them for the next handoff.
          console.error("Meridian could not send its handoff rules", error)
          return await report(State.NEEDS_YOU,
            "Meridian could not send OpenCode the project's handoff rules, so no review started. Ask it to hand off again.")
        }
      }
      await report(State.REVIEW, reply || "OpenCode finished its turn.")
    }
    async function observe() {
      let reply = []
      const pending = new Set()
      for await (const { type, data } of ctx.event.subscribe({ types, signal: controller.signal })) {
        if ((data.sessionID ?? data.form?.sessionID) !== session) continue
        try {
          switch (type) {
            case "session.inbox.enqueued":
              if (data.item.type === "user" && !pending.size)
                await report(State.WORKING, "OpenCode received a prompt.", { prompt: data.item.payload.text })
              break
            case "session.execution.started":
              pending.clear()
              await report(State.WORKING, "OpenCode is working.")
              // fall through to reset the text of the final model step
            case "session.step.started":
              reply = []
              break
            case "session.text.ended":
              reply.push(data.text)
              break
            case "permission.asked":
            case "form.created":
              pending.add(data.id ?? data.form.id)
              await report(State.NEEDS_YOU, data.message || data.form?.title || "OpenCode is waiting for approval.")
              break
            case "permission.replied":
            case "form.replied":
            case "form.cancelled":
              pending.delete(data.requestID ?? data.id ?? data.form?.id)
              if (!pending.size) await report(State.WORKING, "OpenCode is working.")
              break
            case "session.execution.succeeded":
              await finish(reply.join("\n\n"))
              break
            case "session.execution.failed":
              await report(State.NEEDS_YOU, data.error.message || "OpenCode could not complete its turn.", { failed: true })
              break
            case "session.compaction.ended":
              await optional(rules({ compacted: session }))
              break
            case "session.execution.interrupted":
              await report(State.READY, "Turn interrupted.")
              break
          }
        } catch (error) {
          console.error("Meridian could not record OpenCode activity", error)
        }
      }
    }
    void observe().catch(error => { if (!controller.signal.aborted) console.error(error) })
    return () => controller.abort()
  },
}
