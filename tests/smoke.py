"""Exercise the installed wheel without any optional packages."""
from pathlib import Path
from tempfile import TemporaryDirectory

from IPython.core.interactiveshell import InteractiveShell
from IPython.utils.capture import capture_output
from PIL import Image
from sidepng import sidepng_export, sidepng_unpack

shell = InteractiveShell.instance()
assert shell.run_cell("%load_ext sidepng").success
assert shell.find_cell_magic("sp") and shell.find_cell_magic("sidepng")
with TemporaryDirectory() as temp:
    path = Path(temp) / "result.png"
    with capture_output() as cap:
        result = shell.run_cell(f"%%sp {path}\nprint('sidepng smoke test')", store_history=True)
    assert result.success
    assert any("image/png" in item.data for item in cap.outputs)
    with capture_output():
        assert sidepng_export(archive=True) == path
    with Image.open(path) as im:
        im.verify()
    outputs = sidepng_unpack(path)["outputs"]
    assert outputs[0]["kind"] == "stdout"
    assert "sidepng smoke test" in outputs[0]["text"]
print("Wheel imports, both magics register, and PNG export works.")

# Browser fallback uses regular display HTML and doesn't depend on a live comm.
import base64
import re
from io import BytesIO

with capture_output() as cap:
    result = shell.run_cell("%%sp web.png --web\nprint('native text')\n21 * 2", store_history=True)
assert result.success
assert "native text" in cap.stdout
assert not any("application/vnd.jupyter.widget-view+json" in item.data for item in cap.outputs)
web_link = next(item.data["text/html"] for item in cap.outputs if "text/html" in item.data)
assert 'download="web.png"' in web_link
png = base64.b64decode(re.search(r"data:image/png;base64,([^\"]+)", web_link)[1])
with Image.open(BytesIO(png)) as im:
    im.verify()
assert not Path("web.png").exists()
print("Native text and browser download link work without ipywidgets.")

# The sender embeds the exact rendered PNG and uses the pinned local assets.
import json
import sidepng
from sidepng import sidepng_transfer

with TemporaryDirectory() as temp:
    path = Path(temp) / "result.qr.html"
    with capture_output():
        assert sidepng_transfer(path) == path
    html = path.read_text(encoding="utf-8")
    match = re.search(r'<script type="application/json" id="sidepng-payload">(.*?)</script>', html)
    payload = json.loads(match[1])
    content = base64.b64decode(payload["base64"])
    with Image.open(BytesIO(content)) as im:
        im.verify()
    assert b"spNg" not in content
    assert 'href="https://qr.xuanyu.online/v2/binary/"' in html
    assert not re.search(r'<script[^>]*\ssrc=', html)
    escaped = sidepng._sp_sender_html(content, "</script><img>.png").decode("utf-8")
    assert '</script><img>.png' not in escaped
    assert json.loads(re.search(r'id="sidepng-payload">(.*?)</script>', escaped)[1])["name"] == "</script><img>.png"
print("Offline sender loads from package assets and embeds the complete PNG.")
