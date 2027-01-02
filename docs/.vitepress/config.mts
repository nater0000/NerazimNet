import { defineConfig } from 'vitepress'

// project-path URL until a custom subdomain attaches — flip to '/'
// when a CNAME goes live (Pages serves whichever is configured)
const BASE = '/NerazimNet/'

export default defineConfig({
  title: 'NerazimNet',
  description: 'Secure reverse tunnel manager — one-click VPS provisioning and FRP/QUIC tunnels, synced across your devices.',
  base: BASE,
  cleanUrls: true,
  lastUpdated: true,

  head: [
    ['link', { rel: 'icon', type: 'image/png', href: `${BASE}logo.png` }],
    ['meta', { name: 'theme-color', content: '#22c55e' }],
    ['meta', { property: 'og:title', content: 'NerazimNet' }],
    ['meta', { property: 'og:description', content: 'Secure reverse tunnel manager — one-click VPS provisioning and FRP/QUIC tunnels, synced across your devices.' }],
    ['meta', { property: 'og:type', content: 'website' }],
  ],

  themeConfig: {
    logo: { src: '/logo.png', alt: 'NerazimNet' },
    nav: [
      { text: 'Guide', link: '/guide/getting-started' },
      { text: 'Manual', link: '/readme' },
      { text: 'Changelog', link: '/changelog-v0.6.1' },
      { text: 'Releases', link: 'https://github.com/nater0000/nerazimnet/releases/latest' },
      { text: 'Sponsor', link: 'https://buymeacoffee.com/nathan_' },
    ],
    sidebar: [
      {
        text: 'Guide',
        items: [
          { text: 'Getting started', link: '/guide/getting-started' },
          { text: 'Screenshots', link: '/guide/screenshots' },
          { text: 'User manual', link: '/readme' },
        ],
      },
      {
        text: 'Project',
        items: [
          { text: 'iOS companion app', link: '/ios-companion-app' },
          { text: 'CLI & config deploys', link: '/cli-and-config-deploys' },
        ],
      },
      {
        text: 'Changelog',
        collapsed: true,
        items: [
          { text: 'v0.6.1', link: '/changelog-v0.6.1' },
          { text: 'v0.6.0', link: '/changelog-v0.6.0' },
          { text: 'v0.5.3', link: '/changelog-v0.5.3' },
          { text: 'v0.5.2', link: '/changelog-v0.5.2' },
          { text: 'v0.5.1', link: '/changelog-v0.5.1' },
          { text: 'v0.5.0', link: '/changelog-v0.5.0' },
          { text: 'v0.4.1', link: '/changelog-v0.4.1' },
          { text: 'v0.4.0', link: '/changelog-v0.4.0' },
          { text: 'v0.3.0', link: '/changelog-v0.3.0' },
          { text: 'v0.2.4', link: '/changelog-v0.2.4' },
          { text: 'v0.2.3', link: '/changelog-v0.2.3' },
          { text: 'v0.2.2', link: '/changelog-v0.2.2' },
          { text: 'v0.2.1', link: '/changelog-v0.2.1' },
          { text: 'v0.2.0', link: '/changelog-v0.2.0' },
          { text: 'v0.1.4', link: '/changelog-v0.1.4' },
          { text: 'v0.1.3', link: '/changelog-v0.1.3' },
          { text: 'v0.1.2', link: '/changelog-v0.1.2' },
          { text: 'v0.1.1', link: '/changelog-v0.1.1' },
          { text: 'v0.1.0', link: '/changelog-v0.1.0' },
        ],
      },
    ],
    socialLinks: [
      { icon: 'github', link: 'https://github.com/nater0000/nerazimnet' },
    ],
    editLink: {
      pattern: 'https://github.com/nater0000/nerazimnet/edit/main/docs/:path',
      text: 'Edit this page on GitHub',
    },
    search: { provider: 'local' },
    outline: { level: [2, 3], label: 'On this page' },
    footer: {
      message: 'MIT — built on Python + CustomTkinter · <a href="https://buymeacoffee.com/nathan_">Buy me a coffee</a>',
      copyright: 'nater0000',
    },
  },
})
