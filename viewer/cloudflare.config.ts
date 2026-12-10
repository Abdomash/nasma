// Where `cf deploy dist` publishes the built viewer: an assets-only Worker on its own domain.
export default {
  worker: {
    name: 'nasma-viewer',
    compatibilityDate: '2026-11-01',
    domains: ['nasma.abdomash.com'],
  },
}
