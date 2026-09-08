/**
 * USB 设备互斥锁
 *
 * Brother DCP-1618W 的打印和扫描共享同一个 USB 连接，
 * 同时操作会导致 USB 通信冲突。
 * 这个锁确保打印和扫描不会同时访问 USB 设备。
 */

type LockHolder = 'print' | 'scan'

export interface USBLockLease {
  readonly id: number
  readonly holder: LockHolder
}

interface LockWaiter {
  holder: LockHolder
  resolve: (lease: USBLockLease) => void
  reject: (reason: Error) => void
  timeout: NodeJS.Timeout
}

let nextLeaseId = 1
let activeLease: USBLockLease | null = null
const waiters: LockWaiter[] = []

function grantNextLock() {
  if (activeLease || waiters.length === 0) return

  const waiter = waiters.shift()
  if (!waiter) return

  clearTimeout(waiter.timeout)
  const lease = { id: nextLeaseId++, holder: waiter.holder }
  activeLease = lease
  waiter.resolve(lease)
}

/**
 * 获取 USB 设备锁
 * @param holder 谁在请求锁（print / scan）
 * @param timeoutMs 等待超时（毫秒）
 */
export function acquireUSBLock(holder: LockHolder, timeoutMs = 70000): Promise<USBLockLease> {
  return new Promise((resolve, reject) => {
    const waiter: LockWaiter = {
      holder,
      resolve,
      reject,
      timeout: setTimeout(() => {
        const waiterIndex = waiters.indexOf(waiter)
        if (waiterIndex === -1) return

        waiters.splice(waiterIndex, 1)
        reject(new Error(`USB 设备被${activeLease?.holder === 'print' ? '打印' : '扫描'}占用，请稍后再试`))
      }, timeoutMs),
    }

    waiters.push(waiter)
    grantNextLock()
  })
}

/** 释放指定持有者的 USB 设备锁 */
export function releaseUSBLock(lease: USBLockLease) {
  if (!activeLease || activeLease.id !== lease.id) {
    console.warn(`忽略非持有者释放 USB 锁: ${lease.holder}`)
    return
  }

  activeLease = null
  grantNextLock()
}

/** 查询 USB 设备是否被占用 */
export function isUSBBusy(): { busy: boolean; holder: LockHolder | null } {
  return { busy: activeLease !== null, holder: activeLease?.holder ?? null }
}
