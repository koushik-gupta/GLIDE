// Run with node --test after installing @codebuff/sdk as described in README.
const test = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const os = require('node:os')
const fs = require('node:fs')
const plan = require('../src/freebuff.cjs')

test('Codebuff SDK sends the planner prompt and screenshot, and returns assistant text', async t => {
  const cwd = fs.mkdtempSync(path.join(os.tmpdir(), 'bua-test-'))
  t.after(() => fs.rmSync(cwd, { recursive: true, force: true }))
  let sent
  t.mock.method(global, 'fetch', async (url, options) => {
    switch (new URL(url).pathname) {
      case '/api/v1/me': return Response.json({ id: 'test' })
      case '/api/v1/agent-runs': return Response.json({ runId: 'test' })
      case '/api/v1/chat/completions': {
        sent = JSON.parse(options.body)
        const chunk = {
          id: 'test', object: 'chat.completion.chunk', created: 1, model: sent.model,
          choices: [{ index: 0, delta: { role: 'assistant', content: 'OK' }, finish_reason: 'stop' }],
        }
        return new Response('data: ' + JSON.stringify(chunk) + '\n\ndata: [DONE]\n\n',
          { headers: { 'Content-Type': 'text/event-stream' } })
      }
      default: return Response.json({})
    }
  })
  const { CodebuffClient } = require(path.join(os.homedir(), '.glide', 'freebuff', 'node_modules', '@codebuff', 'sdk'))
  const reply = await plan(CodebuffClient, {
    key: 'dummy', model: 'google/gemini-3.1-flash-lite', system: 'Planner instructions',
    history: [['previous request', 'answer']], prompt: 'current request',
    images: [{ type: 'image', image: 'iVBORw0KGgo=', mediaType: 'image/png' }],
  }, cwd)
  assert.equal(reply, 'OK')
  assert.equal(sent.messages[0].role, 'system')
  assert.match(sent.messages[0].content, /Planner instructions/)
  assert.match(JSON.stringify(sent.messages), /previous request/)
  assert.match(JSON.stringify(sent.messages), /current request/)
  assert.match(JSON.stringify(sent.messages), /data:image\/png;base64,iVBORw0KGgo=/)
  assert.equal(sent.tools?.length ?? 0, 0)
})
