// JAAM (Just Another Ai Memory) — OpenCode plugin for the cross-session entity memory.
// V2 host API:
//   ctx.session.hook("prompt",  (event) => ...)  — event { messageID, prompt:{text}, sessionID }
//   ctx.session.hook("context", (event) => ...)  — event { messages: [...] } — inject by pushing
//     { type:"text", text } onto the LAST USER message's content array (V2 shape).
//   ctx.event.subscribe({signal, types}) — AsyncIterable of {type, properties}
//     (positional subscribe("name", handler) is WRONG — silently no-ops)
// gate/record/flush/sweep all live in app/gate.py; this shell only spawns it.
//
// Env:
//   SPHINX_PYTHON  python binary used to run gate.py      (default "python3")
//   SPHINX_GATE    path to gate.py                        (default: ../../app/gate.py
//                                                          relative to this plugin)
//   SPHINX_HOME    state dir for plugin.log + gate buffers (default ~/.sphinx)
import { execFile } from "node:child_process"
import { existsSync, mkdirSync, appendFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"
import { homedir } from "node:os"

const HERE = dirname(fileURLToPath(import.meta.url))
const PY = process.env.SPHINX_PYTHON || "python3"
const GATE = process.env.SPHINX_GATE || join(HERE, "..", "..", "app", "gate.py")
const SPHINX_HOME = process.env.SPHINX_HOME || join(homedir(), ".sphinx")
const MAX_GATE_TEXT = 4000

function run(args, timeoutMs = 20000) {
  return new Promise((resolve) => {
    execFile(PY, [GATE, ...args], { timeout: timeoutMs, encoding: "utf8" },
      (err, stdout, stderr) => {
        resolve({ err, stdout: String(stdout ?? ""), stderr: String(stderr ?? "") })
      })
  })
}

export default {
  id: "sphinx-memory",
  async setup(ctx) {
    const log = (msg) => {
      try {
        mkdirSync(SPHINX_HOME, { recursive: true })
        appendFileSync(join(SPHINX_HOME, "plugin.log"),
          `[${new Date().toISOString()}] ${msg}\n`)
      } catch {}
    }
    if (!existsSync(GATE)) {
      log(`warning: gate.py not found at ${GATE} — set SPHINX_GATE to its path`)
    }
    // sessions whose boot-pack roster still needs injection (context hook)
    const state = { pendingBoot: new Set(), doneBoot: new Set() }
    // assistant-capture bookkeeping: message ids already flushed per session
    const seenAsst = new Map()   // sid -> Set(messageID)

    // one-time runtime probe: log the ctx surface so the working client
    // method for message fetch is verifiable instead of guessed
    try {
      log("ctx keys: ctx=" + Object.keys(ctx ?? {}).sort().join(",") +
        " | session=" + Object.keys(ctx?.session ?? {}).sort().join(",") +
        " | client=" + (ctx?.client
          ? Object.keys(ctx.client).sort().join(",") : "none"))
    } catch {}

    // ---- prompt hook: gate every prompt, remember:, arm boot pack ----
    const onPrompt = async (event) => {
      try {
        const sid = event?.sessionID
        const promptText = String(event?.prompt?.text ?? "").trim()
        log(`prompt sid=${sid} chars=${promptText.length}`)
        if (!sid || !promptText) return
        if (!state.pendingBoot.has(sid) && !state.doneBoot.has(sid)) {
          state.pendingBoot.add(sid)
        }
        const rem = /(?:^|\s)remember:?\s+(.{3,500})/i.exec(promptText)
        if (rem) {
          const r = await run(["--record", rem[1].trim(), "--session", sid])
          if (r.err) log("record error: " + r.err.message)
          else log("recorded operator: " + r.stdout.trim())
        }
        const g = await run(["--gate", promptText.slice(0, MAX_GATE_TEXT),
          "--raw", "--session", sid])
        if (g.err) log("gate error: " + g.err.message)
        else log("gate: " + g.stdout.trim())
      } catch (err) {
        log("prompt hook error: " + (err?.message ?? err))
      }
    }

    // ---- context hook: inject the boot-pack roster once per session ----
    const onContext = async (event) => {
      try {
        if (!state.pendingBoot.size) return
        const messages = event?.messages
        if (!Array.isArray(messages) || messages.length === 0) return
        const lastUser = [...messages].reverse().find((m) => m?.role === "user")
        if (!lastUser) return
        const pack = await run(["--boot-pack"])
        const roster = pack.stdout.trim()
        if (roster) {
          lastUser.content ??= []
          lastUser.content.push({
            type: "text",
            text: roster +
              "\n[sphinx-mcp tools available: profile/record/resolve/topic/" +
              "boot_pack; this block is read-only context]",
          })
          log(`boot-pack injected (${roster.length} chars)`)
        } else {
          log("boot-pack empty, skipped")
        }
        for (const sid of state.pendingBoot) {
          state.doneBoot.add(sid)
          state.pendingBoot.delete(sid)
        }
      } catch (err) {
        log("context hook error: " + (err?.message ?? err))
      }
    }

    // ---- turn-end / teardown flushes ----
    const sidOf = (event) =>
      event?.properties?.sessionID ?? event?.properties?.info?.sessionID ??
      event?.sessionID ?? event?.info?.sessionID ??
      event?.properties?.durable?.aggregateID ??
      event?.durable?.aggregateID

    // ---- assistant capture: NEW-details-only text from the model's replies ----
    let asstShape = null
    let asstPreviewDone = false
    const fetchSessionMessages = async (sid) => {
      // V2 documented accessor: ctx.session.context({ sessionID }) ->
      // readonly SessionMessageInfo[]
      const shapes = [
        ["ctx.session.context({sessionID})",
          () => ctx.session?.context?.({ sessionID: sid })],
      ]
      for (const [label, call] of shapes) {
        try {
          const res = await call()
          if (res == null) continue
          if (asstShape !== label) {
            asstShape = label
            log("assistant fetch via " + label)
          }
          return res
        } catch (err) {
          log(`assistant fetch shape failed [${label}]: ` +
            (err?.message ?? err))
        }
      }
      return null
    }

    const captureAssistant = async (sid) => {
      try {
        const res = await fetchSessionMessages(sid)
        if (!res) { log("assistant fetch: no working client shape"); return }
        const data = res?.data ?? res
        const msgs = Array.isArray(data) ? data
          : Array.isArray(data?.messages) ? data.messages
          : Array.isArray(data?.info) ? data.info : []
        if (msgs.length && !asstPreviewDone) {
          asstPreviewDone = true
          const m0 = msgs[msgs.length - 1]
          log("message shape: keys=" + Object.keys(m0 ?? {}).join(",") +
            " | type=" + (m0?.type ?? "?") +
            " | info=" + (() => {
              try { return JSON.stringify(m0?.info ?? {}).slice(0, 180) }
              catch { return "?" }
            })() +
            " | partTypes=" + (m0?.parts ?? m0?.info?.parts ?? m0?.content ?? [])
              .map((p) => p?.type).join(","))
        }
        let seen = seenAsst.get(sid)
        if (!seen) { seen = new Set(); seenAsst.set(sid, seen) }
        const texts = []
        for (const m of msgs) {
          const mid = m?.info?.id ?? m?.id ?? null
          const role = m?.info?.role ?? m?.role ?? m?.type ?? null
          if (!mid || seen.has(mid) || role !== "assistant") continue
          const parts = m?.content ?? m?.parts ?? m?.info?.parts ?? []
          const txt = parts
            .filter((p) => p?.type === "text" && typeof p?.text === "string")
            .map((p) => p.text).join("\n").trim()
          if (!txt) continue
          seen.add(mid)
          texts.push(txt)
        }
        if (!texts.length) return
        const joined = texts.join("\n").slice(0, 24000)
        const r = await run(["--assistant", joined, "--session", sid], 20000)
        if (r.err) log("assistant gate error: " + r.err.message)
        else log("assistant: " + r.stdout.trim())
      } catch (err) {
        log("assistant capture error: " + (err?.message ?? err))
      }
    }

    const onIdle = async (event) => {
      try {
        const sid = sidOf(event)
        if (!sid) log(`idle event without sid: ${JSON.stringify(event).slice(0, 200)}`)
        // assistant capture first: this turn's model replies land in the raw
        // log before the buffer flush (and any rotation sweep) runs
        if (sid) await captureAssistant(sid)
        const args = sid ? ["--flush", "--session", sid] : ["--flush"]
        const r = await run(args, 150000)   // rotation may LLM-sweep a slab
        if (r.stdout.trim()) log(`flush sid=${sid ?? "*"}: ` + r.stdout.trim())
        if (r.err) log("flush error: " + r.err.message)
      } catch (err) {
        log("idle error: " + (err?.message ?? err))
      }
    }

    const onDeleted = async (event) => {
      await onIdle(event)   // final buffer flush
      try {
        const sid = sidOf(event)
        if (sid) seenAsst.delete(sid)   // freed session bookkeeping
        const args = sid ? ["--sweep", "--session", sid] : ["--sweep"]
        const r = await run(args, 140000)   // local LLM, one pass
        if (r.stdout.trim()) log(`sweep sid=${sid ?? "*"}: ` + r.stdout.trim())
        if (r.err) log("sweep error: " + r.err.message)
      } catch (err) {
        log("sweep handler error: " + (err?.message ?? err))
      }
    }

    await ctx?.session?.hook?.("prompt", onPrompt)
    await ctx?.session?.hook?.("context", onContext)

    // public event stream — idle: buffered flush (+rotation); deleted: final sweep
    const controller = new AbortController()
    let eventSample = 0
    let stepSample = 0
    void (async () => {
      try {
        log("event loop: started")
        for await (const event of ctx.event.subscribe({ signal: controller.signal })) {
          const et = event?.type
          if (et === "session.idle") { log("event: session.idle"); await onIdle(event) }
          else if (et === "session.deleted") { log("event: session.deleted"); await onDeleted(event) }
          else if (et === "session.step.ended") {
            if (stepSample < 2) {
              stepSample++
              log("step.ended payload: " + JSON.stringify(event).slice(0, 220))
            }
            await onIdle(event)
          }
          else if (eventSample < 40) { eventSample++; log("event: " + (et ?? JSON.stringify(event).slice(0, 80))) }
        }
      } catch (err) {
        if (!controller.signal.aborted)
          log("event stream error: " + (err?.message ?? err))
      }
    })()

    // startup catch-up: sweep stale raw logs + leftover slabs from
    // sessions that were closed without being deleted (fire-and-forget)
    run(["--catchup"], 150000).then((r) => {
      if (r.stdout.trim()) log("catchup: " + r.stdout.trim())
      if (r.err) log("catchup error: " + r.err.message)
    })

    log("active: boot pack on first prompt (context hook), gate per prompt, " +
        "flush+rotate on idle, flush+sweep on deleted, catchup on start")
    return () => { controller.abort(); state.pendingBoot.clear() }
  },
}