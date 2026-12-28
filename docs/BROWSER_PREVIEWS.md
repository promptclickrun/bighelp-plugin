# Browser previews

What an agent's browser shows, in the bighelp chat that asked: live while the turn runs, and saved under the answer.
The feature is `native-browser-previews-v1`. The app's side is in bighelp's docs/BROWSER_PREVIEWS.md.

## Live

The app shows a small picture of the page while a browser tool of a chat's running turn works. Looking is read-only:
the plugin never opens, focuses, scrolls or clicks. It sends only `Target.attachToTarget`,
`Target.detachFromTarget`, `Page.captureScreenshot` and one `Runtime.evaluate` with `throwOnSideEffect`.

1. The `tool_request` middleware sees a browser tool start, with its chat, turn, task and tool call.
2. The app asks `browser-previews/live` every 2 seconds. Each ask keeps the pictures coming for 10 seconds. While
   nobody asks, nothing is captured.
3. The agent's process takes a JPEG (720 points wide, at most 256 KB) and puts it in
   `plugin-data/loopdy/browser-previews.sqlite3`. The dashboard's routes run in another process and read it there.
   The file is the host user's only (`0600`), and `secure_delete` clears what was taken out.
4. The turn's end deletes the picture. A turn whose end nobody saw goes when the chat browses again, or after 15
   minutes.

### Whose page

A chat sees only the tab that its own tool drove last:

- The app names the chat and a tool call it saw start. Another chat gets `ended`, also with the same agent.
- The picture comes from the tab Hermes recorded for the task (`_driven_target_id` on the task's supervisor), over
  Hermes' plugin seam `SUPERVISOR_REGISTRY.capture`. Hermes has no public name for that tab yet. When it isn't there,
  the preview is text. The seam's default page is never used: in a shared browser it can be another chat's tab, or
  the person's.
- In Hermes 1.0 a `browser_exec` call without `session` uses one browser session for the whole computer, so two chats
  can drive one tab. The chat that drove it last has it, and the other gets text.

### What stays text

- Pages with a password, a card or a one-time code field, and payment frames.
- Addresses that aren't public HTTPS, or that name an account, sign-in, payment, order or mailbox.
- Browsers with no connection Hermes can share (a cloud browser that Hermes doesn't reach over CDP, older Hermes).

These checks read the address and the form fields. They can't know what a page says, so a public-looking page with
personal content can still show. The person can turn previews off in the app.

`browser_vault` fills in saved sign-ins and never starts a preview.

## Saved

`bighelp_show_browser_result` keeps the page that's open as a card: a title, a link, a short summary, up to five
results to compare, and a picture when the page may have one.

- The plugin puts the card after the turn's own answer (`transform_llm_output`). The answer's words don't change.
  Hermes uses one plugin rewrite, so the shopping rows ([HTML apps](HTML_APPS.md)) come from the same hook.
- The card is a text element named `browser_result`, with a `browser_result` object beside its `props`. The text says
  the same, so an app that doesn't know results shows it as text.
- The picture stays on the host under `result_id`, never in the chat, so it costs the agent no context. The newest 300
  results keep theirs.
- A private page keeps its host name, with no link and no picture.
- The chat's app must list `browser_result` in `renders`. A `people/speaking` note takes up to 16 names now. The app
  sends a ninth only to a plugin with this feature.

## Routes

`POST /api/plugins/loopdy/native/browser-previews/{operation}`, both reads:

- `live` with `{"agentId", "sessionId", "toolCallId", "knownFrameId"?}` answers `{"state": "ended"}`, or
  `{"state": "live", "title", "host", "frameId", "jpeg"?}`. `jpeg` is left out when `knownFrameId` is current.
  `frameId` is null for a page that stays text.
- `picture` with `{"agentId", "resultId"}` answers `{"resultId", "jpeg"}`, or `404 result_not_found`. The ID is 128
  random bits and is only in its own message.
