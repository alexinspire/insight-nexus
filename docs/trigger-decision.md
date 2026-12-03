# Entry trigger decision: Triage Router (`5yRBvzH004HSWZcb`)

## STATUS: CURRENT (VPS) — 2026-12-03

The trigger question this document opened is answered. The runtime is no longer
the laptop; it is n8n **2.48.7** on the VPS at `https://ai.viralgen.app`.

* **Trigger:** the VPS triage workflow `5IWlv3shMPpl91BL` uses
  `telegramTrigger` v1.5 and is **published**, on the VPS `telegramApi`
  credential `insight-bot`.
* **No inbound exposure is needed for this entry.** The Telegram Trigger
  long-polls Telegram over an *outbound* connection, so no inbound webhook, no
  tunnel and no reverse proxy is required for it. What is public is only the
  n8n UI/API host that nginx serves at `https://ai.viralgen.app`; nginx
  hard-404s `/mcp-server` there, port 5678 itself is bound to loopback only,
  and the instance MCP endpoint is reachable **only over the tailnet** via
  `tailscale serve`.
* **The "tunnel isolation" open question is CLOSED.** It was a question about
  exposing the n8n process (and its `/mcp-server/http` endpoint) to the
  internet in order to receive Telegram webhooks. Polling removes the need for
  that exposure entirely: no webhook is exposed, and MCP is not exposed.
* **Message shape now comes from the Telegram message object.** The trigger
  emits the update; the text the router routes arrives as
  `message.text` on that object rather than from a hand-built body. Replies go
  back to the sender: the published workflow addresses the chat as
  `$('Start').item.json.message.chat.id`, i.e. the `chat.id` of the message that
  started the run. Entry and side effect are the same channel and the same
  credential, exactly as the recommendation below argued — only the topology
  differs.
* **The laptop is build-only + rollback** until the 48-hour observation window
  closes, then decommissioned. See `docs/vps-observation.md`. The laptop n8n and
  its `Clara` credential stay in place as the rollback target; nothing in this
  document is an instruction to change either runtime.

What this supersedes in the text below: every "public surface", "tunnel" and
"deferred VPS" statement, and both copies of the "Open question: tunnel
isolation" section. The comparison of trigger *types* (webhook, cron, email,
chat) and the reasoning that picked chat remain valid; the topology they assume
does not.

---

> **Superseded by the above.** Everything below this line is the pre-VPS
> decision record: it describes the laptop-only instance, the trigger
> comparison made against it, and open questions that are now closed. It is
> kept as history, not as current guidance.

Status: decision record. This document changes nothing in n8n. The workflow
currently has `Start` = Manual Trigger, `active: false`, `triggerCount: 0`, and
14 nodes. Every option below would replace that trigger node and go live only
when a human publishes the workflow in the UI.

Credential inventory checked through the n8n MCP `list_credentials` call: ten
credentials, including `Clara` (`telegramApi`) and `Postgres account`
(`postgres`). There is no `imap`, `smtp`, Slack, or Gmail credential. No secret
values are reproduced here.

## What the router needs from any trigger

The pipeline is `Start → Health Check → Set Message → Call Router → Write
Ledger → Route By Label → handlers`. `Call Router` POSTs
`{message, run_id, deadline_ms: 5000}` to `http://host.docker.internal:8000/v1/route`
with `Idempotency-Key: {run_id}:1`. The HTTP node allows up to 30 s; the body
asks the service for a 5 s deadline. The only route branch with an external
side effect is `Remind: Telegram`, and it sends
`$('Set Message').item.json.message` to the Clara chat.

So any production trigger must:

1. Produce a natural-language `message` and a stable `run_id`. `run_id` is the
   seam's idempotency key; a retry with a new one writes a second
   `run_ledger` row.
2. Still pass through `Set Message`, because the remind branch reads that node
   by name, not the trigger.
3. Decide what "delivery" means when the caller retries or the trigger
   re-delivers.

Two things no trigger choice fixes. First, the workflow is synchronous, so an
entry that expects a reply waits for the router and the handler. Second, the
existing dead-man switch watches `heartbeat:*` and `switch_alive:*`, not this
workflow: a webhook can 404, a Telegram webhook can be unregistered, or an IMAP
connection can go quiet while the heartbeat stays green. There is no liveness
check on the entry surface today.

## At a glance

| Entry | Node (version) | Credential in this instance | Ad-hoc text | Remind → Telegram | Public surface | Ops cost |
| --- | --- | --- | --- | --- | --- | --- |
| Webhook | `webhook` (2.2) | None by default; no dedicated auth credential | Yes, if the caller sends it | Yes, but Telegram stays one-way | Yes — tunnel or reverse proxy | High |
| Cron / schedule | `scheduleTrigger` (1.4) | None | No | Only fixed or queued text | No | Low |
| Email | `emailReadImap` (2.2) | `imap` — **not present** (no `smtp` either) | Yes, from the body | Yes, but the reply leaves via Telegram | No inbound; outbound IMAP | Medium |
| Chat (Telegram) | `telegramTrigger` (1.5) | `telegramApi` `Clara` — **present** | Yes, free text | Yes — same chat, same credential | Yes, for Telegram's webhook call | Medium-high |

## 1. Webhook

**What it needs.** `n8n-nodes-base.webhook` v2.2 with a path, an HTTP method
(`POST`), and a response mode. No credential is required with
`authentication: none`; the alternatives are basic auth, header auth, JWT, or
n8n OAuth2. There is no dedicated inbound-webhook credential in this instance —
the only `httpHeaderAuth` item is `IN Embedding`, which belongs to the embedding
path and should not be reused for an inbound route. A new header-auth credential
(or `none` plus a private listener) is the honest setup. The workflow must map
`$json.body.message` and a `run_id` into `Set Message`. With
`responseMode: onReceived` the webhook returns 200 before routing;
`lastNode` or `responseNode` makes the caller wait for the router and the
handler.

**What it does not provide.** A caller, a public hostname, TLS, retries, or a
queue; authentication is optional and off by default. The webhook is only as
reachable as n8n itself, and this n8n runs on the laptop at `localhost:5678`;
from the internet it needs a tunnel or a reverse proxy, which is another
supervised process with its own URL and lifecycle. A raw webhook also provides no
delivery semantics:
if the caller times out at 30 s or retries with a new `run_id`, you get a
duplicate ledger row; if it retries with the same `run_id`, the service's
idempotency table is what saves you. Someone still has to write the client that
types the message.

**Remind → Telegram.** Yes. A `message` in the request body flows through
`Set Message`, and the remind branch sends it to Telegram. But the requester is
a machine, not a conversation; there is no chat to answer into and Telegram
remains a one-way notification.

**Operational cost in this topology.** Highest. It adds an internet-facing
endpoint to a laptop that sleeps and reboots, plus TLS, auth, and a tunnel whose
URL and process must be kept alive. A local-only webhook is cheap but only
useful to a process on the same host, so it is not an entry surface for a
person. A VPS would remove the tunnel, but the VPS is deferred.

## 2. Cron / schedule

**What it needs.** `n8n-nodes-base.scheduleTrigger` v1.4, the same node the
heartbeat already uses, with no credential. It takes a `rule.interval` and a
`misfirePolicy` (`skip` or `coalesce`). Because there is no external input, the
workflow must still supply a `message` and `run_id` for `Set Message`; both
would be constants (`run_id` could be `triage:<ms>`).

**What it does not provide.** Ad-hoc messages. A schedule fires on time, not on
request, so the router sees the same hardcoded instruction on every tick. It
has no notion of who asked or where a reply should go. It can become a
reminder engine only by adding storage and a due-reminder query, and this
workflow has neither. It also cannot carry a new "remind me at 6" request into
the pipeline.

**Remind → Telegram.** Only for a fixed or externally queued message. The
branch will send whatever `Set Message` holds, so the action itself works. But
there is no fresh request to remind anyone about; calling that support for the
use case would be misleading.

**Operational cost in this topology.** Lowest. No credential, no public
surface, and already proven by `heartbeat.workflow.ts`. The cost is volume and
noise: every tick calls the router and writes a `run_ledger` row whether or not
there is anything to triage. Pick a misfire policy so a suspended laptop does
not replay a burst on wake.

## 3. Email

**What it needs.** `n8n-nodes-base.emailReadImap` v2.2 and an `imap`
credential (host, port, TLS, user, and password or provider app password). This
instance has no `imap` credential and no `smtp` credential. Gmail would be a
different node and OAuth credential (`gmailTrigger`), also absent. The trigger
outputs an email object, not a `message`: a Set or Code step must extract the
body (plain or HTML), strip quoted replies and signatures, and choose a
`run_id`; the `Message-ID` is the natural stable choice.

**What it does not provide.** A request/response surface you control. n8n keeps
an IMAP connection open (IDLE when the server supports it, with reconnect and
poll fallback), so a provider that throttles or drops IDLE can delay or silence
the trigger. The node tracks the last message UID, and its own source notes
that UIDs can change, so duplicates are possible; the `postProcessAction`
option also warns that choosing "nothing" means an email is processed multiple
times. It can go quiet without an error when the connection drops, a known IMAP
failure mode. Email also carries HTML, attachments, signatures, and reply chains
that the router must strip, and it adds an inbox to provision, secure, and
monitor (spam, quota, password rotation). It does not provide a reply path by
itself: the reminder still leaves via Telegram, so the conversation is split
unless you also add SMTP.

**Remind → Telegram.** Yes, for the text it can extract. The body can flow into
`Set Message`, and the remind branch sends it to Telegram. The mechanism works;
the asymmetry — ask by email, get the reminder in Telegram — is the problem.

**Operational cost in this topology.** Medium. It needs no inbound public
surface, because IMAP is an outbound mailbox connection, so it is the one
ad-hoc option that could run on the laptop without a tunnel. That is a real
advantage. The price is a new credential and mailbox, provider-dependent
latency, duplicate handling, and a second identity to secure. If the laptop is
off, mail waits at the provider and is processed later, which is a resilience
advantage over webhook and chat.

## 4. Chat (Telegram)

"Chat" here means the Telegram bot already wired as the output (`Clara`,
`telegramApi`), not a new Slack or Gmail app. Slack would need a Slack app,
signing secret, and a Slack credential — none exist here. The built-in n8n Chat
Trigger is a web-chat page served by n8n; it still needs a reachable host and is
a different surface from a messaging chat.

**What it needs.** `n8n-nodes-base.telegramTrigger` v1.5 with
`updates: ['message']` and the existing `telegramApi` credential `Clara`.
`additionalFields.chatIds` should restrict it to the one known chat. The
workflow must map `$json.message.text` to `message` and use a stable `run_id`;
`update_id` is the natural choice because it survives a re-delivery of the same
update and keeps the `Idempotency-Key` stable. `Set Message` stays in place for
the remind branch.

**What it does not provide.** A public surface of its own. The Telegram Trigger
registers a webhook with Telegram, so n8n's webhook URL must be reachable from
Telegram's servers — a public host or a tunnel. It does not provide structured
input: the payload is free text plus Telegram metadata, so commands and
attachments need their own handling. The bot is addressable by anyone who knows
it; `chatIds` filters at the trigger, but the endpoint is still public. Its
retry and queue are finite, not an indefinite offline mailbox.

**Remind → Telegram.** Yes, and it is the only option where the entry and the
side effect are the same channel and the same credential. The user types in the
Clara chat; the reminder comes back to the Clara chat. No second identity and no
email-to-Telegram split.

**Operational cost in this topology.** Medium-high. No new credential, but it
needs the same public webhook surface as the webhook option: a supervised tunnel
now, a VPS later. The tunnel must be up whenever the bot is expected to answer,
and laptop sleep or reboot breaks it until it reconnects. Telegram's retry
behavior is a small delivery advantage over a raw webhook. The dead-man switch
does not watch this webhook, so a silently unregistered Telegram webhook looks
like a quiet bot, not an alarm.

## Recommendation

Choose the **Telegram Trigger (chat)** as the entry point for the triage router.
It is the only option that puts an ad-hoc natural-language instruction and the
one implemented side effect (`Remind: Telegram`) in the same channel with the
same `Clara` credential; `update_id` gives the seam a stable idempotency key for
free. The honest precondition is a reachable webhook URL: on today's
laptop-only instance that means a supervised tunnel, and until it exists the
workflow stays on the manual trigger and unpublished — do not mistake "the node
validates" for "the entry works." Why not webhook: it carries the same public
webhook cost as Telegram but no chat, no client, and no retry semantics;
you would still have to build the thing that types the message. Why not cron: it
cannot carry an ad-hoc message, so the router would route the same hardcoded
string every tick and the remind branch would become a fixed reminder or need a
queue that does not exist. Why not email: there is no IMAP credential or mailbox
in this instance, the connection can go quiet or duplicate, and it splits the
conversation — the user asks by email and the reminder arrives in Telegram.

## Open question: tunnel isolation

The recommended Telegram Trigger needs a public URL for the webhook.
The current n8n instance exposes `/mcp-server/http` on the same
process, and that endpoint has full read/write workflow capability
including `publish_workflow`. Any tunnel that exposes port 5678
makes that endpoint internet-reachable.

Options:
- **Path-filtered tunnel** — Tailscale Funnel or Cloudflare Tunnel
  forwarding only `/webhook/*` and `/rest/*`. `/mcp-server/*` stays
  unreachable externally.
- **Separate webhook port** — configure `WEBHOOK_URL` on a distinct
  port that is the only thing tunneled; the UI and `/mcp-server/*`
  stay on 5678, untunneled.
- **Defer to the VPS** — whole surface behind a filtered reverse
  proxy in prod (deferred per G.3).

Until one of these is in place, "Telegram Trigger with tunnel" is
not a buildable checkpoint. The Form Trigger path (C1) remains the
honest way to exercise the trigger-agnostic path on the laptop today.

## Open question: tunnel isolation

The recommended Telegram Trigger needs a public URL for the webhook.
The current n8n instance exposes `/mcp-server/http` on the same
process, and that endpoint has full read/write workflow capability
including `publish_workflow`. Any tunnel that exposes port 5678
makes that endpoint internet-reachable.

Options:
- **Path-filtered tunnel** — Tailscale Funnel or Cloudflare Tunnel
  forwarding only `/webhook/*` and `/rest/*`. `/mcp-server/*` stays
  unreachable externally.
- **Separate webhook port** — configure `WEBHOOK_URL` on a distinct
  port that is the only thing tunneled; the UI and `/mcp-server/*`
  stay on 5678, untunneled.
- **Defer to the VPS** — whole surface behind a filtered reverse
  proxy in prod (deferred per G.3).

Until one of these is in place, "Telegram Trigger with tunnel" is
not a buildable checkpoint. The Form Trigger path (C1) remains the
honest way to exercise the trigger-agnostic path on the laptop today.
