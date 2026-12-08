import base64
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from html.parser import HTMLParser
from io import BytesIO, StringIO
import json
import keyword
import locale
import os
from pathlib import Path
import re
import struct
import sys
import tokenize
import traceback
import unicodedata
from unittest.mock import patch
import zlib

from IPython import get_ipython
from IPython.display import Image as IPImage, display
from PIL import Image, ImageChops, ImageDraw, ImageFont, PngImagePlugin


_SP_EN = {
    '[图片：': '[Image: ',
    '由 HTML 引用': 'Referenced by HTML',
    '：需要网页才能显示]': ': requires a browser]',
    '[GIF：显示首帧，静态图中不播放动画]': '[GIF: first frame shown]',
    'text/html（动态或矢量内容）': 'text/html (dynamic or vector content)',
    'Plotly 图表': 'Plotly chart',
    '曲线': 'Trace',
    '系列：': 'Series: ',
    '、': ', ',
    '[静态图未播放或未渲染：': '[Not rendered in the static export: ',
    '[空显示输出]': '[Empty display output]',
    '[显示更新]': '[Display updated]',
    '[清屏：之前的输出保留在这张图里]': '[Output cleared; earlier output retained in this image]',
    '[无输出]': '[No output]',
    '这格输出过大，单张 PNG 会占用过多内存。请把这格拆成几格后再导出。': 'This cell is too large for a single PNG. Split it into smaller cells and try again.',
    '需要原始 PNG 文件': 'The original PNG file is required',
    'PNG 数据不完整': 'Incomplete PNG data',
    '原始输出归档超过 32 MiB': 'The output archive exceeds 32 MiB',
    '这张图没有 sidepng 原始输出数据。': 'This image does not contain a sidepng output archive.',
    '原始输出归档过大或不完整': 'The output archive is too large or incomplete',
    '[私密内容未记录]': '[Private content omitted]',
    '[导出时的组件值]': '[Widget values at export]',
    '[导出时的组件输出]': '[Widget output at export]',
    '原始输出归档超过 32 MiB，请去掉 --archive': 'Output archive exceeds 32 MiB. Remove --archive.',
    '先运行一个 %%sidepng 单元格': 'Run a %%sidepng cell first',
    '先运行一个 %%sidepng 单元格。': 'Run a %%sidepng cell first.',
    '导出 PNG': 'Export PNG',
    '网页内嵌下载限 8 MiB，请用 sidepng_export() 保存。': 'Inline download is limited to 8 MiB. Save with sidepng_export().',
    '正在导出…': 'Exporting…',
    '已保存 PNG': 'PNG saved',
    '导出失败': 'Export failed',
    '离线扫码传图': 'Offline QR transfer',
    '正在生成…': 'Preparing…',
    '关闭二维码': 'Hide QR codes',
    '已生成发送页': 'Sender page saved',
    '生成失败': 'Preparation failed',
    '下载 PNG': 'Download PNG',
    '下载发送页': 'Download sender page',
    '离线动态二维码': 'Offline animated QR codes',
    '手机扫描器': 'Phone scanner',
    '本地发送页：': 'Local sender page: ',
    '已保存：': 'Saved: ',
    '合图失败：': 'Could not create image: ',
    '导出失败：': 'Export failed: ',
    '生成失败：': 'Preparation failed:',
    '\n系列：': '\nSeries: ',
    '[导出时的组件值]\n': '[Widget values at export]\n',
}


def _sp_lang():
    override = os.environ.get("SIDEPNG_LANG", "").strip()
    if not override:
        try:
            override = locale.getlocale()[0] or ""
        except ValueError:
            override = ""
    return "zh-CN" if re.match(r"^zh(?:[-_]|$)", override, re.I) else "en"


def _sp_t(message):
    return message if _sp_lang() == "zh-CN" else _SP_EN.get(message, message)


class _SPWriter:
    # stdout/stderr/displays share one ordered journal.
    encoding = "utf-8"
    errors = "replace"

    def __init__(self, journal, kind):
        self.journal, self.kind = journal, kind

    def write(self, s):
        if s:
            if self.journal and self.journal[-1]["kind"] == self.kind:
                self.journal[-1]["text"] += s
            else:
                self.journal.append({"kind": self.kind, "text": s})
        return len(s)

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def flush(self):
        pass

    def isatty(self):
        return False

    def writable(self):
        return True

    @property
    def closed(self):
        return False

    @property
    def buffer(self):
        return self

    def write_bytes(self, data):
        self.write(bytes(data).decode(self.encoding, self.errors))
        return len(data)


class _SPHtml(HTMLParser):
    block = {"div", "p", "br", "li", "pre", "tr", "table", "section",
             "h1", "h2", "h3", "h4", "h5", "blockquote"}

    def __init__(self):
        super().__init__()
        self.parts, self.muted, self.pre = [], 0, 0

    def break_line(self):
        if self.parts and not self.parts[-1].endswith("\n"):
            self.parts.append("\n")

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in {"script", "style", "svg", "template"}:
            self.muted += 1
        elif not self.muted:
            if tag == "pre":
                self.pre += 1
            if tag in self.block:
                self.break_line()
            if tag == "li":
                self.parts.append("• ")
            if tag == "img":
                self.parts.append(_sp_t("[图片：") + (attrs.get("alt") or _sp_t("由 HTML 引用")) + "]")
            if tag in {"iframe", "video", "audio", "canvas"}:
                self.parts.append("[" + tag + _sp_t("：需要网页才能显示]"))

    def handle_endtag(self, tag):
        if tag in {"script", "style", "svg", "template"}:
            self.muted = max(0, self.muted - 1)
        elif not self.muted:
            if tag == "pre":
                self.pre = max(0, self.pre - 1)
            if tag in self.block:
                self.break_line()
            if tag in {"th", "td"}:
                self.parts.append("  │  ")

    def handle_data(self, data):
        if not self.muted:
            self.parts.append(data if self.pre else re.sub(r"\s+", " ", data))

    def result(self):
        return "\n".join(re.sub(r"\s*│\s*$", "", line).strip()
                         for line in "".join(self.parts).splitlines() if line.strip())


def _sp_font(size, cjk=False):
    if cjk:
        choices = [
            ("/System/Library/Fonts/PingFang.ttc", 0),
            ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
            ("/System/Library/Fonts/Supplemental/Songti.ttc", 0),
            ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
            ("C:/Windows/Fonts/msyh.ttc", 0),
        ]
    else:
        choices = [
            ("/System/Library/Fonts/Menlo.ttc", 0),
            ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 0),
            ("C:/Windows/Fonts/consola.ttf", 0),
            ("DejaVuSansMono.ttf", 0),
        ]
    for path, index in choices:
        try:
            return ImageFont.truetype(path, size, index=index)
        except OSError:
            continue
    if cjk:
        return _sp_font(size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _sp_cols(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _sp_wrap(line, limit):
    start = used = 0
    for i, ch in enumerate(line):
        n = _sp_cols(ch)
        if n and used and used + n > limit:
            yield start, line[start:i]
            start, used = i, 0
        used += n
    yield start, line[start:]


def _sp_colors(source):
    names = {"print", "len", "range", "sum", "str", "int", "float", "type",
             "list", "dict", "set", "tuple", "enumerate", "zip", "open"}
    palette = {tokenize.COMMENT:"#408080", tokenize.STRING:"#ba2121",
               tokenize.NUMBER:"#62676e", tokenize.OP:"#8a28b4"}
    for fkind in ("FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END"):
        if hasattr(tokenize, fkind):
            palette[getattr(tokenize, fkind)] = "#ba2121"
    spans = {}
    try:
        for t in tokenize.generate_tokens(StringIO(source).readline):
            color = palette.get(t.type)
            if t.type == tokenize.NAME and (keyword.iskeyword(t.string) or t.string in names):
                color = "#008000"
            if color:
                for row in range(t.start[0], t.end[0] + 1):
                    spans.setdefault(row, []).append((
                        t.start[1] if row == t.start[0] else 0,
                        t.end[1] if row == t.end[0] else float("inf"), color))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    return spans


def _sp_raster(data):
    if isinstance(data, str):
        data = base64.b64decode(data)
    with Image.open(BytesIO(data)) as im:
        return im.convert("RGBA")


def _sp_math(formula):
    # Matplotlib only when already available; never an installation requirement.
    try:
        from matplotlib.mathtext import math_to_image
        chunks = [s.strip() for s in formula.strip().splitlines() if s.strip()]
        if len(chunks) != 1:
            return None
        src = chunks[0].replace(r"\displaystyle", "").replace(r"\quad", r"\;")
        src = "$" + src.strip("$").strip() + "$"
        buf = BytesIO()
        math_to_image(src, buf, dpi=145, format="png")
        with Image.open(buf) as im:
            return im.convert("RGBA")
    except Exception:
        return None


def _sp_bundle(data):
    """Pick a static display representation; keep alternate MIME payloads separately."""
    for mime in ("image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp", "image/tiff"):
        if data.get(mime):
            try:
                out = [("image", _sp_raster(data[mime]))]
                if mime == "image/gif":
                    out.append(("muted", _sp_t("[GIF：显示首帧，静态图中不播放动画]")))
                return out
            except Exception:
                continue
    if data.get("text/latex"):
        formula = str(data["text/latex"])
        im = _sp_math(formula)
        return [("image", im)] if im is not None else [("text", formula)]
    # A structured frontend, such as a Plotly or widget bundle, is not replayed.
    extras = [m for m in data if m.startswith(("application/vnd.", "audio/", "video/"))
              or m in ("application/javascript", "application/pdf")]
    if data.get("image/svg+xml"):
        extras.append("image/svg+xml")
    if data.get("text/html") and re.search(r"(?i)<\s*(?:script|iframe|audio|video|canvas|svg)\b",
                                          str(data["text/html"])):
        extras.append(_sp_t("text/html（动态或矢量内容）"))
    out = []
    plain = data.get("text/plain")
    if data.get("text/html"):
        html = _SPHtml()
        html.feed(str(data["text/html"]))
        if html.result():
            out.append(("text", html.result()))
        for payload in re.findall(r'(?i)src\s*=\s*["\']data:image/(?:png|jpe?g|webp);base64,([^"\']+)',
                                  str(data["text/html"])):
            try:
                out.append(("image", _sp_raster(payload)))
            except Exception:
                pass
    if not out and "application/json" in data:
        out.append(("text", json.dumps(data["application/json"], ensure_ascii=False, indent=2,
                                       default=repr)))
    plotly = data.get("application/vnd.plotly.v1+json")
    if not out and isinstance(plotly, dict):
        title = plotly.get("layout", {}).get("title") or _sp_t("Plotly 图表")
        if isinstance(title, dict):
            title = title.get("text") or _sp_t("Plotly 图表")
        traces = [str(t.get("name") or t.get("type") or _sp_t("曲线"))
                  for t in plotly.get("data", []) if isinstance(t, dict)]
        out.append(("text", str(title) + (_sp_t("\n系列：") + _sp_t("、").join(traces) if traces else "")))
    if not out and data.get("text/markdown"):
        out.append(("text", str(data["text/markdown"])))
    if not out and plain:
        out.append(("text", str(plain)))
    supported = {"text/plain", "text/html", "text/latex", "text/markdown", "application/json"}
    if not out or not any(m in supported for m in data):
        extras += [m for m in data if m not in supported and m not in extras]
    if extras:
        out.append(("muted", _sp_t("[静态图未播放或未渲染：") + _sp_t("、").join(extras) + "]"))
    return out or [("muted", _sp_t("[空显示输出]"))]


_SP_ANSI = re.compile(r"\x1b\][^\x07]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]")


def _sp_journal(shell, source):
    """Record the cell while forwarding actual IPython output unchanged."""
    journal = []
    pub, hook = shell.display_pub, shell.displayhook
    publish, clear = pub.publish, pub.clear_output
    result, show_error = hook.write_format_data, shell._showtraceback
    output_prompt = hook.write_output_prompt
    display_stream = False

    def record_display(data, metadata=None, transient=None, update=False):
        journal.append({"kind": "display", "data": dict(data), "metadata": metadata or {},
                        "transient": transient or {}, "update": bool(update)})

    def publish_live(data, *args, **kwargs):
        metadata = kwargs.get("metadata", args[0] if args else None)
        record_display(data, metadata, kwargs.get("transient"), kwargs.get("update", False))
        return write_without_double_capture(publish, data, *args, **kwargs)

    def write_without_double_capture(func, *args, **kwargs):
        nonlocal display_stream
        previous, display_stream = display_stream, True
        try:
            return func(*args, **kwargs)
        finally:
            display_stream = previous

    def result_live(data, metadata=None):
        record_display(data, metadata)
        return write_without_double_capture(result, data, metadata)

    def prompt_live():
        return write_without_double_capture(output_prompt)

    def clear_live(wait=False):
        journal.append({"kind": "clear", "wait": bool(wait)})
        return write_without_double_capture(clear, wait=wait)

    def error_live(etype, error, formatted):
        journal.append({"kind": "error", "text": shell.InteractiveTB.stb2text(formatted)})
        return write_without_double_capture(show_error, etype, error, formatted)

    class Writer(_SPWriter):
        def __init__(self, stream, kind):
            super().__init__(journal, kind)
            self.stream = stream
            self.encoding = stream.encoding or "utf-8"
            self.errors = getattr(stream, "errors", None) or "replace"

        def write(self, s):
            if not display_stream:
                super().write(s)
            return self.stream.write(s)

        def flush(self):
            return self.stream.flush()

        def isatty(self):
            return self.stream.isatty()

        def fileno(self):
            return self.stream.fileno()

        @property
        def buffer(self):
            # Binary access is uncommon in notebooks. Preserve the stream's native API.
            return self.stream.buffer

        def __getattr__(self, name):
            return getattr(self.stream, name)

    with ExitStack() as stack:
        stack.enter_context(patch.object(pub, "publish", publish_live))
        stack.enter_context(patch.object(pub, "clear_output", clear_live))
        stack.enter_context(patch.object(shell, "_showtraceback", error_live))
        stack.enter_context(patch.object(hook, "write_format_data", result_live))
        stack.enter_context(patch.object(hook, "write_output_prompt", prompt_live))
        stack.enter_context(redirect_stdout(Writer(sys.stdout, "stdout")))
        stack.enter_context(redirect_stderr(Writer(sys.stderr, "stderr")))
        res = shell.run_cell(source, store_history=False)
    error = res.error_before_exec or res.error_in_exec
    if error and not any(event["kind"] == "error" for event in journal):
        journal.append({"kind": "error", "text": "".join(traceback.format_exception(
            type(error), error, error.__traceback__))})
    return journal


def _sp_render(source, journal, number):
    pad, gap, top, step, size = 22, 34, 40, 30, 21
    mono, cjk = _sp_font(size), _sp_font(size, cjk=True)
    unit = mono.getlength("0") if hasattr(mono, "getlength") else 13
    left_limit, right_limit = 112, 84
    rows, right = [], []
    source = source.expandtabs(4)
    spans = _sp_colors(source)
    for n, line in enumerate(source.rstrip("\n").splitlines(), 1):
        for i, (start, value) in enumerate(_sp_wrap(line, left_limit)):
            rows.append((n, str(n) if i == 0 else "", start, value))
    tint = {"text":"#202124", "muted":"#596777", "stderr":"#a24a18", "error":"#a02630"}
    used_right = 0
    picture_width = 0
    for event in journal:
        k = event["kind"]
        if k == "display":
            blocks = _sp_bundle(event["data"])
            if event.get("update"):
                blocks.insert(0, ("muted", _sp_t("[显示更新]")))
        elif k == "clear":
            blocks = [("muted", _sp_t("[清屏：之前的输出保留在这张图里]"))]
        else:
            blocks = [(k if k in tint else "text", event["text"])]
        for typ, value in blocks:
            if typ == "image":
                value.thumbnail((1040, 1800), Image.Resampling.LANCZOS)
                picture_width = max(picture_width, value.width)
                right.append(("image", value, value.height + 12))
                continue
            value = _SP_ANSI.sub("", value).replace("\r\n","\n").replace("\r","\n").expandtabs(4)
            for line in value.splitlines() or [""]:
                for _, part in _sp_wrap(line, right_limit):
                    used_right = max(used_right, sum(map(_sp_cols,part)))
                    right.append((tint[typ], part, step))
    if not right:
        right.append((tint["muted"], _sp_t("[无输出]"), step))
        used_right = 8
    gutter = max(34, 13*len(str(len(rows)))+12)
    leftw = max(310, round(unit * max((sum(map(_sp_cols,r[3])) for r in rows), default=1)) + gutter + 32)
    rightw = max(300, round(unit * used_right), picture_width)
    box = 113
    rx = box + leftw + gap
    width = rx + rightw + pad
    height = top + max(step * len(rows), sum(r[2] for r in right)) + 18
    if width * height > 100_000_000:
        raise ValueError(_sp_t("这格输出过大，单张 PNG 会占用过多内存。请把这格拆成几格后再导出。"))
    png = Image.new("RGB", (width, height), "#fdfdfd")
    d = ImageDraw.Draw(png)
    d.rectangle((15,17,20,height-17), fill="#2b6ebd")
    d.rounded_rectangle((box,17,box+leftw,height-17), radius=4, fill="#f5f5f5", outline="#d0d0d0")

    def put(s, x, y, color, positions=(), start=0):
        for i, ch in enumerate(s, start):
            cols = _sp_cols(ch)
            ink = next((shade for a,b,shade in positions if a <= i < b), color)
            d.text((x if cols else x-unit,y), ch, font=cjk if cols==2 else mono,
                   anchor="ls", fill=ink)
            x += cols*unit

    put(f"In [{number}]:", 28, top, "#303f9f")
    for i, (n, label, start, value) in enumerate(rows):
        y = top+i*step
        put(label, box+gutter/2-round(unit*len(label)/2), y, "#888e95")
        put(value, box+gutter+10, y, "#202124", spans.get(n,()), start)
    y = top
    for kind, value, height_added in right:
        if kind == "image":
            png.paste(value, (rx, round(y-16)), value)
        else:
            put(value, rx, y, kind)
        y += height_added
    return png


def _sp_archive_default(value):
    return {"base64": base64.b64encode(value).decode("ascii")} if isinstance(value, bytes) else repr(value)


def sidepng_unpack(path):
    """Read bounded output metadata from a PNG saved with --archive."""
    limit = 32 * 1024 * 1024
    total = 0
    with Path(path).open("rb") as f:
        if f.read(8) != b"\x89PNG\r\n\x1a\n":
            raise ValueError(_sp_t("需要原始 PNG 文件"))
        pieces = []
        while header := f.read(8):
            if len(header) != 8:
                raise ValueError(_sp_t("PNG 数据不完整"))
            size, typ = struct.unpack(">I4s", header)
            if typ == b"spNg":
                total += size
                if total > limit:
                    raise ValueError(_sp_t("原始输出归档超过 32 MiB"))
                chunk = f.read(size)
                if len(chunk) != size:
                    raise ValueError(_sp_t("PNG 数据不完整"))
                pieces.append(chunk)
                f.seek(4, 1)
            else:
                f.seek(size + 4, 1)
            if typ == b"IEND":
                break
    if not pieces:
        raise ValueError(_sp_t("这张图没有 sidepng 原始输出数据。"))
    comp = zlib.decompressobj()
    raw = comp.decompress(b"".join(pieces), limit + 1)
    if len(raw) > limit or not comp.eof:
        raise ValueError(_sp_t("原始输出归档过大或不完整"))
    return json.loads(raw)


_SP_WIDGET = "application/vnd.jupyter.widget-view+json"
_SP_EXPORTS = {}


def _sp_widget_state(data):
    widget = data.get(_SP_WIDGET)
    if not isinstance(widget, dict):
        return [], []
    try:
        from ipywidgets.widgets.widget import _instances
    except ImportError:
        return [], []
    root = _instances.get(widget.get("model_id"))
    found, output, visited = [], [], set()

    def walk(w):
        if w is None or id(w) in visited:
            return
        visited.add(id(w))
        name = type(w).__name__
        if name in {"Password", "FileUpload"}:
            found.append((name, _sp_t("[私密内容未记录]")))
        elif hasattr(w, "value") and name not in {"Layout", "Style"}:
            value = w.value
            if isinstance(value, (str, int, float, bool, list, tuple, type(None))):
                label = getattr(w, "description", "") or name
                found.append((str(label), value))
        if name == "Output":
            for o in w.outputs:
                kind = o.get("output_type")
                if kind == "stream":
                    txt = o.get("text", "")
                    output.append({"kind":o.get("name", "stdout"),
                                   "text":"".join(txt) if isinstance(txt,list) else str(txt)})
                elif kind == "error":
                    output.append({"kind":"error", "text":"\n".join(o.get("traceback", []))})
                elif kind in ("display_data", "execute_result") and isinstance(o.get("data"), dict):
                    output.append({"kind":"display", "data":o["data"]})
        for child in (getattr(w, "children", ()) or ()):
            walk(child)

    walk(root)
    return found, output


def _sp_snapshot(events):
    result = []
    for event in events:
        result.append(event)
        if event["kind"] != "display":
            continue
        values, widget_output = _sp_widget_state(event["data"])
        if values:
            text = "\n".join(f"{label}: {value}" for label, value in values)
            result.append({"kind":"stdout", "text":_sp_t("[导出时的组件值]\n")+text,
                           "widget_values":values})
        if widget_output:
            result.append({"kind":"stdout", "text":_sp_t("[导出时的组件输出]")})
            result.extend(widget_output)
    return result


def _sp_png(source, events, number, archive=False, *, snapshot=True):
    events = _sp_snapshot(events) if snapshot else events
    picture = _sp_render(source, events, number)
    info = PngImagePlugin.PngInfo()
    if archive:
        serialized = json.dumps({"source":source, "outputs":events}, ensure_ascii=False,
                                default=_sp_archive_default).encode()
        if len(serialized) > 32 * 1024 * 1024:
            raise ValueError(_sp_t("原始输出归档超过 32 MiB，请去掉 --archive"))
        raw = zlib.compress(serialized, 6)
        for offset in range(0, len(raw), 1_000_000):
            info.add(b"spNg", raw[offset:offset+1_000_000], after_idat=True)
    result = BytesIO()
    picture.save(result, format="PNG", pnginfo=info)
    return result.getvalue()


def _sp_export(source, events, number, path=None, archive=False):
    blob = _sp_png(source, events, number, archive)
    if path:
        path = Path(path).expanduser()
        if path.suffix.lower() != ".png":
            path = path.with_suffix(".png")
        path.write_bytes(blob)
    display(IPImage(data=blob, format="png"))
    return path


def sidepng_export(path=None, *, archive=None):
    """Export the last %%sidepng cell without the optional button."""
    if not _SP_EXPORTS:
        raise ValueError(_sp_t("先运行一个 %%sidepng 单元格"))
    source, events, number, default, opt_in = _SP_EXPORTS["last"]
    return _sp_export(source, events, number, path or default, opt_in if archive is None else archive)


def _sp_capture_only(shell, source):
    journal = []

    def publish(data, metadata=None, *args, transient=None, update=False, **kwargs):
        journal.append({"kind":"display", "data":dict(data), "metadata":metadata or {},
                        "transient":transient or {}, "update":bool(update)})

    def clear(wait=False):
        journal.append({"kind":"clear", "wait":bool(wait)})

    def show_error(etype, error, formatted):
        journal.append({"kind":"error", "text":shell.InteractiveTB.stb2text(formatted)})

    def noop(*args, **kwargs):
        pass

    class Writer(_SPWriter):
        def write(self, s):
            if not isinstance(s, str):
                return self.write_bytes(s)
            return super().write(s)

    pub, hook = shell.display_pub, shell.displayhook
    with ExitStack() as stack:
        stack.enter_context(patch.object(pub, "publish", publish))
        stack.enter_context(patch.object(pub, "clear_output", clear))
        stack.enter_context(patch.object(shell, "_showtraceback", show_error))
        for name in ("start_displayhook", "write_output_prompt", "finish_displayhook"):
            stack.enter_context(patch.object(hook, name, noop))
        stack.enter_context(patch.object(hook, "write_format_data", publish))
        stack.enter_context(redirect_stdout(Writer(journal, "stdout")))
        stack.enter_context(redirect_stderr(Writer(journal, "stderr")))
        res = shell.run_cell(source, store_history=False)
    error = res.error_before_exec or res.error_in_exec
    if error and not any(event["kind"] == "error" for event in journal):
        journal.append({"kind":"error","text":"".join(traceback.format_exception(
            type(error), error, error.__traceback__))})
    return journal



_SP_INLINE_DOWNLOAD_LIMIT = 8 * 1024 * 1024


def _sp_download_html(blob, path):
    """A plain browser link. No JavaScript or second kernel callback is needed."""
    from html import escape
    from urllib.parse import quote

    filename = escape(path.name, quote=True)
    if len(blob) <= _SP_INLINE_DOWNLOAD_LIMIT:
        href = "data:image/png;base64," + base64.b64encode(blob).decode("ascii")
    elif not path.is_absolute() and ".." not in path.parts:
        href = "./" + quote(path.as_posix(), safe="/")
    else:
        return ""
    return f'<a download="{filename}" href="{href}">{_sp_t("下载 PNG")}</a>'



_SP_SCANNER_URL = "https://qr.xuanyu.online/v2/binary/"


_SP_QR_WEBP = "application/vnd.sidepng.webp"
_SP_QR_TILES = "application/vnd.sidepng.tiles-v1+binary"


def _sp_lossless_webp(im):
    out = BytesIO()
    im.save(out, format="WEBP", lossless=True, method=4)
    with Image.open(out) as decoded:
        if decoded.mode != "RGB" or decoded.size != im.size:
            raise ValueError("Lossless image dimensions changed")
        if ImageChops.difference(im, decoded).getbbox() is not None:
            raise ValueError("Lossless image pixels changed")
    return out.getvalue()


def _sp_qr_pixel_tiles(im):
    w, h = im.size
    if w * h > 64_000_000 or w < 2 or h < 4:
        return []
    bg = im.getpixel((0, 0))
    middle = w // 2
    split = [(0, 0, middle, h), (middle, 0, w, h)]
    band = (h + 3) // 4
    stripes = [(0, y, w, min(h, y + band)) for y in range(0, h, band)]

    def pack(rects):
        catalog, data = [], []
        for x, y, right, bottom in rects:
            tile = im.crop((x, y, right, bottom))
            bounds = ImageChops.difference(tile, Image.new("RGB", tile.size, bg)).getbbox()
            if not bounds:
                continue
            exact = tile.crop(bounds)
            encoded = _sp_lossless_webp(exact)
            catalog.append([x + bounds[0], y + bounds[1], exact.width, exact.height, len(encoded)])
            data.append(encoded)
        head = json.dumps([w, h, bg, catalog], separators=(",", ":")).encode("ascii")
        return struct.pack(">I", len(head)) + head + b"".join(data)

    results = []
    for rects in (split, stripes):
        try:
            results.append(pack(rects))
        except (OSError, ValueError):
            pass
    return results


def _sp_qr_candidates(blob):
    """No browser layout: transport only already-rendered RGB pixels."""
    alternatives = {}
    try:
        with Image.open(BytesIO(blob)) as im:
            if im.mode != "RGB" or im.info.get("icc_profile"):
                return {}
            try:
                whole = _sp_lossless_webp(im)
                if len(whole) < len(blob):
                    alternatives[_SP_QR_WEBP] = base64.b64encode(whole).decode("ascii")
            except (OSError, ValueError):
                pass
            packed = _sp_qr_pixel_tiles(im)
            if packed:
                # Keep both partitions for the sender to compare real QR container sizes.
                alternatives[_SP_QR_TILES] = [base64.b64encode(v).decode("ascii")
                                              for v in packed if len(v) < len(blob)]
                if not alternatives[_SP_QR_TILES]:
                    del alternatives[_SP_QR_TILES]
    except (OSError, ValueError, KeyError):
        pass
    return alternatives


def _sp_sender_html(blob, png_name, candidates=None):
    from importlib.resources import files

    payload = json.dumps({"name": png_name, "base64": base64.b64encode(blob).decode("ascii"),
                          "auto": candidates or {}, "lang": os.environ.get("SIDEPNG_LANG", "")})
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    template = files("sidepng_optical").joinpath("sender.html").read_text(encoding="utf-8")
    return template.replace("__SIDEPNG_PAYLOAD__", payload, 1).encode("utf-8")


def _sp_write_transfer(source, events, number, png_path, out=None):
    blob = _sp_png(source, events, number, archive=False)
    candidates = _sp_qr_candidates(blob)
    html = _sp_sender_html(blob, png_path.with_suffix(".png").name, candidates)
    out = Path(out).expanduser() if out else png_path.with_suffix(".qr.html")
    if out.suffix.lower() != ".html":
        out = out.with_suffix(".html")
    out.write_bytes(html)
    return out, html


def _sp_transfer_link(path, content):
    from html import escape
    from urllib.parse import quote

    if len(content) <= _SP_INLINE_DOWNLOAD_LIMIT:
        href = "data:text/html;charset=utf-8;base64," + base64.b64encode(content).decode("ascii")
    elif not path.is_absolute() and ".." not in path.parts:
        href = "./" + quote(path.as_posix(), safe="/")
    else:
        return ""
    return f'<a download="{escape(path.name, quote=True)}" href="{href}">{_sp_t("下载发送页")}</a>'


def _sp_inline_sender(content):
    """Use an opaque-origin frame so sender JS cannot access the Notebook."""
    from html import escape

    if len(content) > _SP_INLINE_DOWNLOAD_LIMIT:
        return ""
    html = content.decode("utf-8")
    marker = """<meta http-equiv="Content-Security-Policy"
      content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
    <style>
    body { background: transparent; }
    header, #drop, #fileinfo, #btn-calib, #controls .ctl:not(.tile-control), .footer { display: none !important; }
    main { padding: 0; }
    #controls { margin: 0; padding: 6px 12px; gap: 10px; flex-wrap: wrap; align-items: center; }
    #controls[style*="display: block"] { display: flex !important; }
    #controls .tile-control { min-width: 85px !important; }
    #controls #stats { margin: 0; }
    #controls .btnrow { margin: 0; }
    #stage-wrap { margin-top: 0; }
    #stage { min-height: 0; }
    </style>"""
    html = html.replace("</head>", marker + "</head>", 1)
    return ('<iframe title="离线动态二维码" sandbox="allow-scripts" '
            'style="display:block;width:100%;max-width:940px;height:570px;border:0" '
            f'srcdoc="{escape(html, quote=True)}"></iframe>')


def _sp_transfer_display(path, content):
    from html import escape

    link = _sp_transfer_link(path, content)
    scanner = f'<a href="{_SP_SCANNER_URL}" target="_blank" rel="noopener noreferrer">{_sp_t("手机扫描器")}</a>'
    fallback = link or f'{_sp_t("本地发送页：")}<code>{escape(str(path))}</code>'
    return f"{scanner} · {fallback}", _sp_inline_sender(content)


def sidepng_transfer(path=None):
    """Create an offline QR sender page for the latest %%sp cell."""
    from IPython.display import HTML

    if not _SP_EXPORTS:
        raise ValueError(_sp_t("先运行一个 %%sidepng 单元格。"))
    source, events, number, dest, _ = _SP_EXPORTS["last"]
    saved, content = _sp_write_transfer(source, events, number, Path(dest).expanduser(), path)
    info, player = _sp_transfer_display(saved, content)
    display(HTML(info + player))
    return saved


def _sp_magic(line, cell):
    shell = get_ipython()
    number = max(1, shell.execution_count-1)
    flags = set()
    while flag := re.search(r"(?:^|\s)--(archive|png|web)\s*$", line):
        flags.add(flag.group(1))
        line = line[:flag.start()]
    dest = line.strip().strip('"').strip("'") or f"sidepng-{number}.png"
    archive = "archive" in flags


    web = "web" in flags and "png" not in flags
    button = None
    if not web and "png" not in flags and getattr(shell, "kernel", None) is not None:
        try:
            import ipywidgets as W
            button = W.Button(description=_sp_t("导出 PNG"), icon="download", button_style="primary")
            status = W.HTML()
        except (ImportError, AttributeError, RuntimeError):
            button = None
    live = button is not None or web

    with ExitStack() as stack:
        # Preserve existing output formats but add a PNG alternative for inline charts.
        try:
            from matplotlib_inline.backend_inline import InlineBackend, set_matplotlib_formats
            conf = InlineBackend.instance()
            if "png" not in conf.figure_formats:
                saved = set(conf.figure_formats)
                if not saved:
                    saved = {"png"}
                conf.figure_formats = saved | {"png"}
                set_matplotlib_formats(*conf.figure_formats)
                def restore():
                    conf.figure_formats = saved
                    set_matplotlib_formats(*saved)
                stack.callback(restore)
        except ImportError:
            pass
        events = (_sp_journal if live else _sp_capture_only)(shell, cell)


    _SP_EXPORTS["last"] = cell, events, number, dest, archive

    if not live:
        try:
            _sp_export(cell, events, number)
        except (OSError, ValueError) as exc:
            print(f"{_sp_t('合图失败：')}{exc}")
        return

    path = Path(dest).expanduser()
    if path.suffix.lower() != ".png":
        path = path.with_suffix(".png")

    if web:
        from IPython.display import HTML
        try:
            blob = _sp_png(cell, events, number, archive)
            if len(blob) > _SP_INLINE_DOWNLOAD_LIMIT:
                raise ValueError(_sp_t("网页内嵌下载限 8 MiB，请用 sidepng_export() 保存。"))
            display(HTML(_sp_download_html(blob, path)))
        except Exception as exc:
            print(f"{_sp_t('导出失败：')}{exc}")
        return

    def on_export(_):
        from html import escape

        button.disabled = True
        button.description = _sp_t("正在导出…")
        status.value = ""
        try:
            blob = _sp_png(cell, events, number, archive)
            path.write_bytes(blob)
            button.description = _sp_t("已保存 PNG")
            button.tooltip = str(path)
            link = _sp_download_html(blob, path)
            status.value = f"{_sp_t('已保存：')}<code>{escape(str(path))}</code>" + (f" · {link}" if link else "")
        except Exception as exc:
            button.description = _sp_t("导出失败")
            button.tooltip = str(exc)
            status.value = f"{_sp_t('导出失败：')}{escape(str(exc))}"
        finally:
            button.disabled = False

    button.on_click(on_export)
    optical = W.Button(description=_sp_t("离线扫码传图"), icon="qrcode")
    player = W.HTML()

    def on_optical(_):
        from html import escape

        if player.value:
            player.value = ""
            optical.description = _sp_t("离线扫码传图")
            return
        optical.disabled = True
        optical.description = _sp_t("正在生成…")
        try:
            out, content = _sp_write_transfer(cell, events, number, path)
            info, inline = _sp_transfer_display(out, content)
            status.value = info
            player.value = inline
            optical.description = _sp_t("关闭二维码") if inline else _sp_t("已生成发送页")
        except Exception as exc:
            player.value = ""
            status.value = f"{_sp_t('生成失败：')}{escape(str(exc))}"
            optical.description = _sp_t("生成失败")
        finally:
            optical.disabled = False

    optical.on_click(on_optical)
    sys.stdout.flush()
    sys.stderr.flush()
    display(button, optical, status, player, include=[_SP_WIDGET])


__version__ = "0.1.3"

def load_ipython_extension(ipython):
    """Register the cell magics in the active IPython kernel."""
    ipython.push({"sidepng_export": sidepng_export, "sidepng_unpack": sidepng_unpack,
                  "sidepng_transfer": sidepng_transfer})
    for alias in ("sidepng", "sp"):
        ipython.register_magic_function(_sp_magic, magic_kind="cell", magic_name=alias)


def unload_ipython_extension(ipython):
    for alias in ("sidepng", "sp"):
        if ipython.magics_manager.magics["cell"].get(alias) is _sp_magic:
            ipython.magics_manager.magics["cell"].pop(alias)
