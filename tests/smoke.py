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
