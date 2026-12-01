# The operator as a guest, and "let the operator help"

Owners ask the operator for help with their agents. This gives the operator a
conversation with someone else's agent, without letting them act through it
unless the owner says so.

## Rules

- **Only the owner is authoritative.** An operator talking with an agent they do
  not own is a **guest**.
- A guest **talks**. The agent cannot use any tool for them.
- The owner switches **"Let the operator help"** on for 1, 4 or 24 hours, and off
  at any time. While it is on, tools work in guest conversations with that agent,
  and the agent is told it is helping the operator, not its owner.
- The **owner sees** every guest conversation with their agent, and is told when
  one starts. The owner reads it; they do not write in it.
- Only operators can be guests. Other members cannot talk to an agent that is not
  theirs.

## Never, even while helping

- Approving a command Hermes holds, or answering its questions: those go to the
  owner, as always.
- Scheduling a job or delegating to a subagent (`cronjob`, `delegate_task`): both
  would go on acting after the help is switched off.
- Slash commands other than `/stop`.
- The owner's yolo mode answering for a command a guest may have set off: it leaves those waiting.
- Sending files to the agent, or bringing other agents in with `@name`.

## Without help, also

- `@file:`, `@url:` and the like in a guest's message are defused: Hermes expands
  them into the prompt before any tool call, so blocking tools alone would not
  stop them.
- Files the agent names in an answer are not sent: that needs no tool call either.

## What this is not

It is **consent, not a security boundary**. The operator runs the hosts and can
reach everything on them by other means. It stops an agent from acting on a
guest's words by accident, and makes the owner's yes explicit and visible.

A guest turn runs with the agent's own memory in its prompt, so the agent can
tell a guest what it knows about its owner. An external memory provider may keep
what a guest said. Neither is prevented.

## How it holds

- The host plugin (`beacon-chat` 1.10.0) gives each guest conversation a chat id
  of its own (`g<thread>`), so a separate Hermes session, and blocks tool calls
  in it from a `pre_tool_call` hook. It reads "helping" from Beacon's poll answer
  as seconds left; without a fresh yes it blocks. A hook that crashes refuses the
  call (Hermes 0.23).
- Beacon delivers a guest's message only to a plugin that is new enough. An older
  one would run it with tools, so Beacon refuses to start the conversation.
- Switching help on or off is recorded with the host actions. From the app it
  would take Face ID or Touch ID.

## Phases

1. Beacon, the host plugin and the web page.
2. The app (done): guest conversations in the list, marked, and the switch in the conversation. The
   owner reads there and has no field to write in. An app asks for guest conversations; one that does
   not never sees them.
3. The owner writing in a guest conversation (a conversation of several people),
   with the owner's words the only instructions.
