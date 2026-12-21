// OpenCode v2 server plugin. Only the conversation belonging to this tab reports to its bridge.
import { spawn } from "node:child_process"

const types = ["session.inbox.enqueued", "session.execution.started", "session.step.started",
  "session.text.ended", "session.execution.succeeded", "session.execution.failed",
  "session.execution.interrupted", "permission.asked", "permission.replied",
  "form.created", "form.replied", "form.cancelled"]

export default {
  id: "meridian-workstream",
  async setup(ctx) {
    const { MERIDIAN_OC_SESSION: session, MERIDIAN_TERMINAL: terminal, MERIDIAN_OC_BRIDGE: bridge,
      MERIDIAN_OC_LAUNCH: launch, MERIDIAN_OC_PYTHON: python } = process.env
    if (!session || !terminal || !bridge || !launch || !python) return

    // Apply the same Linear key gate to commands run by the agent, including commands in child sessions.
    await ctx.shell.hook("create.before", event => {
      if (/local\.meridian\.linear|linear-(?:ask|share)/i.test(event.command.replace(/[\\'"\x60\s]/g, ""))) {
        event.command = "echo 'Meridian holds commands that use its Linear key. Draft the change for the owner.' >&2; exit 1"
      }
    })

    const controller = new AbortController()
    async function report(state, detail, prompt) {
      await new Promise((resolve, reject) => {
        const child = spawn(python, [bridge, "opencode-event", terminal, session, launch], { stdio: ["pipe", "ignore", "inherit"] })
        child.on("error", reject)
        child.stdin.on("error", reject)
        child.on("close", code => code === 0 ? resolve() : reject(new Error("Meridian bridge exited " + code)))
        child.stdin.end(JSON.stringify({ state, detail, prompt }))
      })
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
                await report("Working", "OpenCode received a prompt.", data.item.payload.text)
              break
            case "session.execution.started":
              pending.clear()
              await report("Working", "OpenCode is working.")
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
              await report("Needs you", data.message || data.form?.title || "OpenCode is waiting for approval.")
              break
            case "permission.replied":
            case "form.replied":
            case "form.cancelled":
              pending.delete(data.requestID ?? data.id ?? data.form?.id)
              if (!pending.size) await report("Working", "OpenCode is working.")
              break
            case "session.execution.succeeded":
              await report("Review", reply.join("\n\n") || "OpenCode finished its turn.")
              break
            case "session.execution.failed":
              await report("Needs you", data.error.message || "OpenCode could not complete its turn.")
              break
            case "session.execution.interrupted":
              await report("Ready", "Turn interrupted.")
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
