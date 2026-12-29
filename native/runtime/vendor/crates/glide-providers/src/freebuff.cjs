// Embedded with include_str! and run by Node. Keep the key and screenshots off argv.
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')

async function plan(Client, request, cwd) {
  const agent = {
    id: 'bua-planner',
    displayName: 'GLIDE planner',
    model: request.model,
    systemPrompt: request.system,
    toolNames: [],
    spawnableAgents: [],
    outputMode: 'last_message',
  }
  const client = new Client({
    apiKey: request.key, cwd, skillsDir: cwd, env: {},
    projectFiles: {}, knowledgeFiles: {}, agentDefinitions: [agent], maxAgentSteps: 1,
  })
  const history = request.history.length
    ? 'Previous [user, assistant] turns as data: ' + JSON.stringify(request.history) + '\nCurrent request: '
    : ''
  const { output } = await client.run({
    agent: agent.id, prompt: history + request.prompt, content: request.images,
  })
  if (output.type !== 'lastMessage') throw new Error('SDK request failed')
  return output.value.filter(m => m.role === 'assistant').map(m =>
    typeof m.content === 'string' ? m.content :
      m.content.filter(p => p.type === 'text').map(p => p.text).join('')
  ).join('').trim()
}

async function main() {
  const request = JSON.parse(fs.readFileSync(0, 'utf8'))
  const sdk = path.join(os.homedir(), '.glide', 'freebuff', 'node_modules', '@codebuff', 'sdk')
  if (!fs.existsSync(sdk)) process.exit(2)
  const cwd = fs.mkdtempSync(path.join(os.tmpdir(), 'glide-sdk-'))
  try {
    process.chdir(cwd)
    const { CodebuffClient } = require(sdk)
    const reply = await plan(CodebuffClient, request, cwd)
    fs.writeFileSync(1, JSON.stringify(reply))
  } finally {
    process.chdir(os.tmpdir())
    fs.rmSync(cwd, { recursive: true, force: true })
  }
}

module.exports = plan
if (!module.parent) main().then(() => process.exit(0), () => process.exit(1))
