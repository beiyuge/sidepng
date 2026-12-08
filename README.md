# sidepng

An IPython extension that puts numbered Python code on the left and cell output on the right of a single PNG. Rendering runs locally in the active kernel.

In a Jupyter Notebook or JupyterLab kernel:

```python
%pip install sidepng
```

Load the extension once per kernel:

```python
%load_ext sidepng
```

Then prepend a cell magic to the code you want to export:

```python
%%sp result.png
print("Hello from sidepng")
```

`%%sidepng` is an alias. With the optional widget extra (`%pip install "sidepng[widgets]"`), a widget-capable kernel displays native output and a separate **导出 PNG** button. The button saves the file on the kernel and provides a download link in the notebook. Without widgets, a PNG preview is shown. To save from a separate cell:

```python
from sidepng import sidepng_export
sidepng_export("result.png")
```

- If the browser renders a button but clicks do not reach the kernel, `%%sp result.png --web` provides a plain browser download link on trusted notebook frontends, without a widget callback (up to 8 MiB; snapshot taken when the cell runs). `%%sp result.png --png` forces the PNG preview.
- Captures text, errors, rich display, and inline raster plots. Use `%matplotlib inline` when plotting with Matplotlib.
- Live widgets remain interactive in the notebook. Export includes supported widget values and outputs already synchronized to the kernel. PNG does not preserve interaction, browser-only state, animation, web layout, or media playback. Unsupported outputs are labeled; an SVG-only display uses a static fallback.
- Saved images include the cell source and output. Review them before sharing. The optional `--archive` flag additionally embeds captured raw MIME data in the PNG and is **off by default**.
- The package itself does not download resources or upload your notebook or PNG. Your own notebook code, dependencies, and live frontend outputs can have their own behavior.

## Offline QR transfer

Click **离线扫码传图**, download/open the generated HTML, and press **开始播放**. Open the [receiver](https://qr.xuanyu.online/) on the phone and point its camera at the full-size animated code. No notebook data is uploaded: the sender HTML contains the PNG and transfers it optically. The receiver can be prepared online in advance. For a browser that cannot relay widget clicks, call `sidepng_transfer()` in a new cell. Treat the sender HTML like the exported image.

The offline sender is based on [QRtransfer](https://github.com/odcpw/QRtransfer/tree/06f919eb5b16c81fc764c58f7d79373ffa11ffc4). Bundled third-party license texts are in `src/sidepng_optical/` and in the generated sender page.

## 中文速用

每次新开内核运行一次 `%load_ext sidepng`。要合图的代码格第一行写 `%%sp 结果.png`。支持组件时，单元格原有输出照常显示，点「导出 PNG」会显示保存位置和下载链接。网页按钮没反应时，用 `%%sp 结果.png --web` 直接生成浏览器下载链接；也可用 `--png` 强制显示合图，或在另一个单元格调用 `sidepng_export()` 手动保存。

## Maintainer release

Run **Release** in GitHub Actions on `main` with `publish` unchecked to build and smoke-test. Configure a pending [PyPI Trusted Publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/) for project `sidepng`, workflow `release.yml`, environment `pypi`, and this repository. Then run the same workflow with `publish` checked. The build job has no publishing credentials; only the separate publish job can request an OIDC token.
