const test = require('node:test')
const assert = require('node:assert/strict')
const { execFile } = require('node:child_process')
const { once } = require('node:events')
const fs = require('node:fs/promises')
const http = require('node:http')
const { buffer } = require('node:stream/consumers')
const os = require('node:os')
const path = require('node:path')
const { promisify } = require('node:util')

test('push uploads a ZIP with relative paths and excludes private and ignored files', { timeout: 15000 }, async t => {
  const cwd = await fs.mkdtemp(path.join(os.tmpdir(), 'triage-push-'))
  t.after(() => fs.rm(cwd, { recursive: true, force: true }))
  await fs.mkdir(path.join(cwd, 'src'))
  await fs.writeFile(path.join(cwd, 'src', 'main.js'), 'console.log(1)')
  await fs.writeFile(path.join(cwd, 'src', '.env'), 'PRIVATE=test')
  await fs.writeFile(path.join(cwd, '.gitignore'), 'ignored.txt\n')
  await fs.writeFile(path.join(cwd, 'ignored.txt'), 'ignore me')

  let upload
  const server = http.createServer(async (req, res) => {
    upload = new Response(await buffer(req), { headers: req.headers })
    res.end(JSON.stringify({ id: 'test', file_count: 2, sha256: 'test' }))
  })
  server.listen(0, '127.0.0.1')
  t.after(() => server.close())
  await once(server, 'listening')
  await promisify(execFile)(process.execPath, [path.join(__dirname, 'bin/triage.js'), 'push', '--release', 'v1'], {
    cwd,
    timeout: 10000,
    env: { ...process.env, TRIAGE_UPLOAD_KEY: 'test', TRIAGE_URL: 'http://127.0.0.1:' + server.address().port },
  })
  const form = await upload.formData()
  assert.equal(form.get('release'), 'v1')
  const zip = Buffer.from(await form.get('file').arrayBuffer())
  assert.equal(zip.readUInt32LE(0), 0x04034b50)
  assert.ok(zip.includes('src/main.js'))
  assert.ok(!zip.includes('.env'))
  assert.ok(!zip.includes('ignored.txt'))
})
