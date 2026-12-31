// Shows the Today page of Run Board in the workspace that is on the screen. Orca keeps a tab in one workspace, so each
// workspace gets its own tab of the page, and the next press shows that tab again.
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'

const PAGE = 'http://127.0.0.1:8790/'
// On Linux a bare `orca` is mostly the screen reader of GNOME.
const ORCA = process.env.ORCA_CLI_COMMAND ?? (process.platform === 'darwin' ? '/Applications/Orca.app/Contents/Resources/bin/orca' : 'orca-ide')

async function tab(...args) {
  const { stdout } = await promisify(execFile)(ORCA, ['browser', 'tab', ...args, '--json'], { timeout: 3000 })
  return JSON.parse(stdout).result
}

export async function show(workspace, run = tab) {
  if (!workspace) return 'Open a workspace first, then show Today.'
  // Orca gives a plug-in "identity:<key>", which is a complete name, or for a workspace without a key its plain id.
  const here = ['--worktree', workspace.startsWith('identity:') ? workspace : `id:${workspace}`]
  const { tabs } = await run('list', ...here)
  const open = tabs.find((t) => t.url.startsWith(PAGE))
  if (open) {
    // Orca still lists a tab that closed a moment ago, and a switch to it gets no answer: then open a new one.
    const shown = await run('switch', '--page', open.browserPageId, ...here, '--focus').catch(() => null)
    if (shown) return
  }
  await run('create', '--url', PAGE, ...here, '--focus')
}

export default function activate(orca) {
  orca.commands.register('show', async () => {
    try {
      return await show((await orca.host.call('workspace.readContext'))?.workspaceId)
    } catch (e) {
      orca.log(`Today did not open: ${e.message} ${e.stdout ?? ''}`) // Orca's own message leaves the reason out: `orca plugin logs local.today`
      throw e
    }
  })
}
