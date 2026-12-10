import { beforeEach, describe, expect, it, vi } from 'vitest'
import { DirectorySource, StaticSource } from '@/data/source'

const remember = vi.fn()
const forget = vi.fn()
vi.mock('./open', () => ({ remember: (s: unknown) => remember(s) }))
vi.mock('@/data/kept', () => ({ forget: () => forget() }))
vi.mock('./route', () => ({ linkDemo: () => {} }))

const { useApp } = await import('./store')

describe('closing a folder', () => {
  beforeEach(() => {
    remember.mockClear()
    forget.mockClear()
  })
  it('keeps the remembered folder when the demo closes', () => {
    useApp.getState().open(new StaticSource('demo', 'demo'), false)
    useApp.getState().close()
    expect([remember.mock.calls.length, forget.mock.calls.length]).toEqual([0, 0])
  })
  it('forgets a folder read in place when it closes', () => {
    useApp.getState().open(new DirectorySource({ name: 'runs' } as FileSystemDirectoryHandle), false)
    useApp.getState().close()
    expect(remember).toHaveBeenCalledWith(null)
    expect(forget).toHaveBeenCalledOnce()
  })
})
