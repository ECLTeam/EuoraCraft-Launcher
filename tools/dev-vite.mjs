/*
 * EuoraCraft Launcher
 * ECLTeam © 2026 GPL-3.0 License
 * https://github.com/ECLTeam/EuoraCraft-Launcher
 * 文件作用：启动本地 Vite，将实际绑定端口交给桌面联调入口。
 */

import { once } from 'node:events'
import { rename, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'

async function runVite(readyPath) {
  const frontendDirectory = process.cwd()
  const frontendRequire = createRequire(resolve(frontendDirectory, 'package.json'))
  const parentClosed = once(process.stdin, 'end')
  process.stdin.resume()

  try {
    const viteModule = pathToFileURL(frontendRequire.resolve('vite'))
    const { createServer } = await import(viteModule.href)
    const server = await createServer({
      root: frontendDirectory,
      server: { host: '127.0.0.1', port: 5173, strictPort: false },
    })
    try {
      await server.listen()
      const address = server.httpServer?.address()
      if (!address || typeof address === 'string') {
        throw new Error('Vite 没有监听 TCP 端口')
      }

      const pendingPath = `${readyPath}.tmp`
      await writeFile(pendingPath, JSON.stringify(address.port), { flag: 'wx' })
      await rename(pendingPath, readyPath)
      await parentClosed
    } finally {
      await server.close()
    }
  } finally {
    process.stdin.pause()
  }
}

try {
  await runVite(process.argv[2])
} catch (error) {
  console.error('Vite 开发服务器失败', error)
  process.exitCode = 1
}
