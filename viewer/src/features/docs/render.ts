import hljs from 'highlight.js/lib/core'
import ini from 'highlight.js/lib/languages/ini'
import json from 'highlight.js/lib/languages/json'
import python from 'highlight.js/lib/languages/python'
import typescript from 'highlight.js/lib/languages/typescript'
import yaml from 'highlight.js/lib/languages/yaml'
import { Marked } from 'marked'
import { resolve } from './content'
import { lex, type Heading, type Table } from './slug'

// hljs' bash grammar colours only builtins and strings; docs' shell blocks are mostly commands
// and flags, so this one marks those: the command, its flags, env assignments, strings, comments.
const cmd = String.raw`(?<=(?:^(?<!\\\n)|&&|\|\||[;|(])[ \t]*)`
const variable = { scope: 'variable', match: /\$\{?\w+\}?/ }
hljs.registerLanguage('shell', () => ({
  name: 'shell',
  aliases: ['sh', 'bash', 'zsh', 'console', 'dotenv', 'env'],
  contains: [
    { scope: 'comment', begin: /(?<=^|\s)#/, end: /$/ },
    { scope: 'string', begin: /"/, end: /"/, contains: [hljs.BACKSLASH_ESCAPE, variable] },
    { scope: 'string', begin: /'/, end: /'/ },
    variable,
    { scope: 'attr', match: new RegExp(cmd + String.raw`[A-Za-z_]\w*(?==)`) },
    { scope: 'title', match: new RegExp(cmd + String.raw`[\w.~/][\w.~/-]*`) },
    { scope: 'meta', match: /(?<=\s)--?[\w-]+/ },
  ],
}))
hljs.registerLanguage('ini', ini)
hljs.registerLanguage('json', json)
hljs.registerLanguage('python', python)
hljs.registerLanguage('typescript', typescript)
hljs.registerLanguage('yaml', yaml)

const esc = (s: string) => s.replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]!)

/** Markdown of page `id` to HTML, plus its h2/h3 headings for the page outline. */
export function render(id: string, md: string) {
  const headings: { id: string; text: string; depth: number }[] = []
  // The anchors of the table being rendered, its header row first (none).
  let rows: (string | undefined)[] = []
  const marked = new Marked({
    gfm: true,
    renderer: {
      heading(t) {
        const { tokens, depth, id: hid, label } = t as Heading
        const inner = this.parser.parseInline(tokens)
        if (depth === 2 || depth === 3) headings.push({ id: hid, text: label, depth })
        if (depth === 1) return '' // the page header shows the title
        // A heading that holds a link can't also be one (links don't nest): it gets no self-link.
        if (/<a\b/.test(inner)) return `<h${depth} id="${hid}">${inner}</h${depth}>`
        return `<h${depth} id="${hid}"><a class="anchor" href="#/docs/${id}#${hid}">${inner}</a></h${depth}>`
      },
      // A reference row gets its anchor, for search to land on.
      table(t) {
        rows = [undefined, ...(t as Table).ids]
        return false
      },
      tablerow({ text }) {
        const rid = rows.shift()
        return `<tr${rid ? ` id="${esc(rid)}"` : ''}>\n${text}</tr>\n`
      },
      code({ text, lang }) {
        const l = (lang ?? '').split(/\s/)[0]
        const body = l && hljs.getLanguage(l) ? hljs.highlight(text, { language: l }).value : esc(text)
        return `<div class="code">${l ? `<span class="lang">${esc(l)}</span>` : ''}<button class="copy" aria-label="Copy code">Copy</button><pre><code>${body}</code></pre></div>`
      },
      link({ href, title, tokens }) {
        const url = resolve(id, href)
        const ext = /^https?:/.test(url) ? ' target="_blank" rel="noreferrer"' : ''
        return `<a href="${esc(url)}"${title ? ` title="${esc(title)}"` : ''}${ext}>${this.parser.parseInline(tokens)}</a>`
      },
      image({ href, title, text }) {
        return `<img src="${esc(resolve(id, href))}" alt="${esc(text)}"${title ? ` title="${esc(title)}"` : ''}>`
      },
      // Raw HTML in the docs points at files next to the page.
      html({ text }) {
        return text.replace(/\bsrc="([^"]+)"/g, (_, s: string) => `src="${esc(resolve(id, s))}"`)
      },
    },
  })
  return { html: marked.parser(lex(md)), headings }
}
