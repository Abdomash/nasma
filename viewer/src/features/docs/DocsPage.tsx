import { Collapsible } from '@base-ui/react/collapsible'
import { Check, ChevronRight, Copy, Search } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import type { Route } from '@/app/route'
import { KEYS } from '@/app/shortcuts'
import { useTitle } from '@/app/title'
import { Logo } from '@/components/Logo'
import { Page, PageTitle } from '@/components/Page'
import { Button } from '@/components/ui/button'
import { Kbd } from '@/components/ui/kbd'
import { cn } from '@/lib/utils'
import { copyText, useCopy } from '@/lib/useCopy'
import { scrollFade } from '@/lib/scrollFade'
import { usePalette } from '@/features/search/store'
import { HOME, pages, sections, titleOf } from './content'
import { render } from './render'

/** Copies the page's Markdown source, so it can be pasted to an agent as is. */
function CopyMarkdown({ md }: { md: string }) {
  const { copied, label, copy } = useCopy('Copy as Markdown')
  return (
    <Button className="flex-none" onClick={() => copy(md)}>
      {copied ? <Check size={16} className="text-ok" /> : <Copy size={16} />}
      <span className="max-sm:sr-only">{label}</span>
    </Button>
  )
}

export function DocsPage({ route }: { route: Extract<Route, { view: 'docs' }> }) {
  const { page, anchor } = route
  const id = Object.hasOwn(pages, page) ? page : HOME
  const md = pages[id]
  const { html, headings } = render(id, md)
  const section = sections.find((s) => s.pages.some((p) => p.id === id))?.title
  const scroller = useRef<HTMLDivElement>(null)
  const article = useRef<HTMLElement>(null)
  // Looked up in the article only: a heading's id may also be one of the app's own (`root`).
  const heading = (hid: string) => article.current?.querySelector<HTMLElement>(`[id="${CSS.escape(hid)}"]`)
  const search = () => usePalette.getState().show('docs')
  const [current, setCurrent] = useState<string>()

  // The section being read: the last heading scrolled past the top of the view.
  useEffect(() => {
    const el = scroller.current
    if (!el) return
    const update = () => {
      const top = el.getBoundingClientRect().top + 120
      let at: string | undefined = headings[0]?.id
      for (const h of headings) if ((heading(h.id)?.getBoundingClientRect().top ?? Infinity) <= top) at = h.id
      if (el.scrollTop + el.clientHeight >= el.scrollHeight - 2) at = headings.at(-1)?.id
      setCurrent(at)
    }
    update()
    el.addEventListener('scroll', update, { passive: true })
    return () => el.removeEventListener('scroll', update)
  }, [headings])

  // Scroll to the heading (or row) in the hash, and flash it as the runs page does a linked row, or
  // to the top: on each visit, even to the place already shown (the route is then a new object with
  // the same fields).
  useEffect(() => {
    const target = anchor && heading(anchor)
    if (!target) return void scroller.current?.scrollTo({ top: 0 })
    target.scrollIntoView({ block: 'start' })
    void target.offsetWidth // restarts the flash on the same element
    target.classList.add('flash')
    return () => target.classList.remove('flash')
  }, [route, anchor])

  useTitle(id === HOME ? null : titleOf(id), 'Docs')

  // The selected page is a solid Ink fill; inside a section, a guide line runs down its left.
  const navLink = (p: { id: string; title: string }, nested = false) => (
    <a
      key={p.id}
      href={`#/docs/${p.id}`}
      aria-current={p.id === id ? 'page' : undefined}
      className={cn(
        'relative flex min-h-8 flex-none items-center rounded-md px-2 py-1.5 text-sm text-fg transition-colors duration-150 hover:bg-hover',
        p.id === id && 'bg-fg font-semibold text-bg hover:bg-fg',
        nested && 'before:absolute before:-inset-y-0.5 before:-left-2 before:w-px before:bg-line',
      )}
    >
      {p.title}
    </a>
  )

  return (
    <Page
      active="docs"
      title={<PageTitle as="div">{section ?? 'Docs'}</PageTitle>}
      actions={<CopyMarkdown md={md} />}
      sidebar={
        <>
          <button
            onClick={search}
            className="mb-3 flex h-8 flex-none items-center gap-2 rounded-md border border-edge bg-bg pr-2 pl-3 text-dim transition-colors hover:text-fg"
          >
            <Search size={16} />
            <span className="flex-1 text-left">Search</span>
            <Kbd keys={[...KEYS.search.keys]} className="text-xs" />
          </button>
          <nav
            ref={scrollFade}
            aria-label="Docs"
            className="scroll-fade -mx-3 flex flex-col gap-1 overflow-auto px-3 pb-3"
          >
            {sections.map((s, i) =>
              s.title ? (
                <Collapsible.Root key={i} defaultOpen className="flex flex-col">
                  <Collapsible.Trigger className="group flex h-8 items-center gap-2 rounded-md px-2 text-xs font-semibold text-dim transition-colors hover:bg-hover hover:text-fg">
                    <span className="flex-1 text-left">{s.title}</span>
                    <ChevronRight
                      size={16}
                      className="transition-transform duration-200 group-data-[panel-open]:rotate-90"
                    />
                  </Collapsible.Trigger>
                  <Collapsible.Panel className="h-(--collapsible-panel-height) overflow-hidden transition-[height,opacity] duration-200 ease-out data-ending-style:h-0 data-ending-style:opacity-0 data-starting-style:h-0 data-starting-style:opacity-0">
                    <div className="mt-1 mb-2 ml-4 flex flex-col gap-1 pl-2">
                      {s.pages.map((p) => navLink(p, true))}
                    </div>
                  </Collapsible.Panel>
                </Collapsible.Root>
              ) : (
                <div key={i} className="flex flex-col gap-1 pb-2">
                  {s.pages.map((p) => navLink(p))}
                </div>
              ),
            )}
          </nav>
        </>
      }
    >
      <div ref={scroller} className="@container h-full min-w-0 overflow-auto">
        {/* Like Vercel's docs: the outline sits at the right edge, the text centred in the space left. */}
        <div className="flex">
          <main className="min-w-0 flex-1 px-6 py-10 @min-[1100px]:px-12">
            <div key={id} className="enter mx-auto max-w-[800px]">
              {/* A stale link lands on Home, but says so. */}
              {id !== page && (
                <p role="status" className="m-0 mb-8 rounded-lg border border-line bg-panel px-4 py-3">
                  No docs page “{page}”.
                </p>
              )}
              <h1 className="m-0 mb-8 text-3xl font-semibold">
                {/* The home page is the site's first impression: it carries the logo. */}
                {id === HOME ? <Logo className="h-12 text-fg" /> : titleOf(id)}
              </h1>
              <article
                ref={article}
                className="prose"
                dangerouslySetInnerHTML={{ __html: html }}
                onClick={async (e) => {
                  // The copy button rendered on each code block.
                  const b = (e.target as HTMLElement).closest('button.copy')
                  const code = b?.parentElement?.querySelector('code')
                  if (!b || !code) return
                  b.textContent = (await copyText(code.textContent ?? '')) ? 'Copied' : 'Copy failed'
                  // One reset per button, so copying again restarts it.
                  clearTimeout(Number(b.getAttribute('data-reset')))
                  b.setAttribute('data-reset', String(setTimeout(() => (b.textContent = 'Copy'), 1200)))
                }}
              />
            </div>
          </main>
          {headings.length > 1 && (
            // Keyed by page: another page's outline is measured afresh, from its top.
            <nav
              key={id}
              ref={scrollFade}
              aria-label="On this page"
              className="scroll-fade sticky top-0 hidden max-h-[calc(100vh-56px)] w-60 flex-none self-start overflow-auto py-10 pr-6 text-sm @min-[880px]:block"
            >
              <div className="pb-3 text-xs font-semibold text-dim">On this page</div>
              <div className="border-l border-line">
                {headings.map((h) => (
                  <a
                    key={h.id}
                    href={`#/docs/${id}#${h.id}`}
                    className={cn(
                      '-ml-px block border-l-2 border-transparent py-1 pl-3 text-dim transition-colors duration-200 hover:text-fg',
                      h.depth === 3 && 'pl-6',
                      h.id === current && 'border-fg font-semibold text-fg',
                    )}
                  >
                    {h.text}
                  </a>
                ))}
              </div>
            </nav>
          )}
        </div>
      </div>
    </Page>
  )
}
