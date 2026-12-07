# Appearance sources

## Clear (클리어)

Clear adapts shadcn/ui’s **Dashboard 01** under the MIT license. The pinned source is `e4734c7c1a09272e5fad0713cee2b35979eedad4`. [Official dashboard preview](https://ui.shadcn.com/blocks/dashboard) · [Official registry item](https://ui.shadcn.com/r/styles/new-york-v4/dashboard-01.json) · [Vendored MIT license](LICENSE-SHADCN)

- The desktop navigation rail and workspace header adapt the `AppSidebar variant="inset"`, `SidebarInset`, and `SiteHeader` composition. [Dashboard layout](https://github.com/shadcn-ui/ui/blob/e4734c7c1a09272e5fad0713cee2b35979eedad4/apps/v4/registry/new-york-v4/blocks/dashboard-01/page.tsx#L13-L38)
- The month’s summary uses the `CardDescription` and `CardTitle` hierarchy, with a small, muted caption above the larger, tabular amount. [Summary card source](https://github.com/shadcn-ui/ui/blob/e4734c7c1a09272e5fad0713cee2b35979eedad4/apps/v4/registry/new-york-v4/blocks/dashboard-01/components/section-cards.tsx#L13-L28)
- Transaction rows adapt the dashboard table’s compact cells and right-aligned numeric columns. [Numeric cells](https://github.com/shadcn-ui/ui/blob/e4734c7c1a09272e5fad0713cee2b35979eedad4/apps/v4/registry/new-york-v4/blocks/dashboard-01/components/data-table.tsx#L221-L267)

## Folio (폴리오)

Folio adapts the free **Tabler** dashboard under the MIT license. The pinned source is Tabler Core 1.8.1, commit `e3df4e1aaa73a5a6225308802504e10a144fb2d0`. [Official dashboard preview](https://preview.tabler.io/) · [Vendored MIT license](LICENSE-TABLER)

- Tabler’s `.subheader` and `.table-vcenter` treatments inform the quiet captions and vertically aligned register. Folio adds a print-style masthead, date columns, and Instrument Serif display amounts. [Subheader source](https://github.com/tabler/tabler/blob/e3df4e1aaa73a5a6225308802504e10a144fb2d0/core/scss/ui/_type.scss#L206-L209) · [Table alignment source](https://github.com/tabler/tabler/blob/e3df4e1aaa73a5a6225308802504e10a144fb2d0/core/scss/ui/_tables.scss#L55-L59)

Both appearances implement these patterns in the ledger’s own HTML and CSS. The daily net-spending chart uses ledger data.

## Fonts

Both files are unmodified Latin WOFF2 subsets served locally. They cover Latin letters and digits. The app uses its system font stack for Hangul and characters outside the included subsets.

| Local file | Use | Upstream files and license |
| --- | --- | --- |
| `fonts/geist-latin.woff2` | Clear’s interface, including tabular amounts. Variable weight. | [Official Google Fonts subset](https://fonts.gstatic.com/s/geist/v5/gyByhwUxId8gMEwcGFU.woff2) · [Font source and attribution](https://github.com/google/fonts/tree/4662aa00aa3cbe69de11428b65ead922c2ab9683/ofl/geist) · [SIL OFL 1.1](LICENSE-GEIST) |
| `fonts/instrument-serif-latin.woff2` | Folio’s display amounts. Regular 400. | [Official Google Fonts subset](https://fonts.gstatic.com/s/instrumentserif/v5/jizBRFtNs2ka5fXjeivQ4LroWlx-6zUTjg.woff2) · [Font source and attribution](https://github.com/google/fonts/tree/4662aa00aa3cbe69de11428b65ead922c2ab9683/ofl/instrumentserif) · [SIL OFL 1.1](LICENSE-INSTRUMENT-SERIF) |

## Bootstrap Icons

The locally served `icons.svg` sprite combines pictograms from Bootstrap Icons 1.13.1 by the Bootstrap Authors under the MIT license. The pinned source is `ce0e49dd063243118a115f17ad1fe1fe7576d552`. [Upstream files](https://github.com/twbs/icons/tree/ce0e49dd063243118a115f17ad1fe1fe7576d552/icons) · [Vendored MIT license](LICENSE-BOOTSTRAP-ICONS)
