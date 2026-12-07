# Appearance sources

## Bootswatch

Mint and Journal adapt Bootswatch Minty and Journal 5.3.8 by Thomas Park, released under the MIT license. The pinned source is commit `bcf464aa10ff5914c2d61608022e9c017328c313`. Each theme’s `_variables.scss` and `_bootswatch.scss` are preserved in `upstream/`. See [Bootswatch 5.3.8](https://github.com/thomaspark/bootswatch/tree/bcf464aa10ff5914c2d61608022e9c017328c313/dist), [Minty source](https://github.com/thomaspark/bootswatch/tree/bcf464aa10ff5914c2d61608022e9c017328c313/dist/minty), [Journal source](https://github.com/thomaspark/bootswatch/tree/bcf464aa10ff5914c2d61608022e9c017328c313/dist/journal), and the [vendored license](LICENSE-BOOTSWATCH).

| Edition | Upstream variables and component styles | Ledger adaptation |
| --- | --- | --- |
| Mint | The `#78c2ad` primary, `#cce8e0` pale pagination color, `.4rem` and `.6rem` radii, and Montserrat headings and buttons. | Pale green stationery surfaces, dark jade controls with white labels, mint selections, and rounded fields. |
| Journal | The `#eb6864` primary, `700` News Cycle typography for headings, navigation, and buttons, and compact default controls. | Cream paper and peach surfaces, berry controls with white labels, coral accents, and tighter corners. |

`themes.css` supplies these palettes to the ledger interface and uses locally available fonts. The original upstream hue is available separately from the darker colors used for foreground text and filled controls.

## Microsoft Fluent Emoji

The illustrations are the 3D variants of Fluent Emoji by Microsoft Corporation, released under the MIT license. The pinned source is commit `1ffb34c752ecf5d402f04cfb4b392c77f57c54bc`. The included WebP files preserve the original 256 × 256 dimensions and alpha channel. See the [Fluent Emoji repository](https://github.com/microsoft/fluentui-emoji/tree/1ffb34c752ecf5d402f04cfb4b392c77f57c54bc) and [vendored license](LICENSE-FLUENT-EMOJI).

| Local file | Use | Upstream artwork |
| --- | --- | --- |
| `art/seedling.webp` | Mint illustration | [Seedling 3D PNG](https://github.com/microsoft/fluentui-emoji/blob/1ffb34c752ecf5d402f04cfb4b392c77f57c54bc/assets/Seedling/3D/seedling_3d.png) |
| `art/peach.webp` | Journal illustration | [Peach 3D PNG](https://github.com/microsoft/fluentui-emoji/blob/1ffb34c752ecf5d402f04cfb4b392c77f57c54bc/assets/Peach/3D/peach_3d.png) |
| `art/basket.webp` | Shopping illustration | [Basket 3D PNG](https://github.com/microsoft/fluentui-emoji/blob/1ffb34c752ecf5d402f04cfb4b392c77f57c54bc/assets/Basket/3D/basket_3d.png) |

## Bootstrap Icons

The twelve pictograms in `icons.svg` come from Bootstrap Icons 1.13.1 by the Bootstrap Authors, released under the MIT license. Each group keeps the upstream icon name and paths. The groups share a local sprite so navigation and transaction icons load in one request. See the [pinned upstream files](https://github.com/twbs/icons/tree/ce0e49dd063243118a115f17ad1fe1fe7576d552/icons) and [vendored license](LICENSE-BOOTSTRAP-ICONS).
