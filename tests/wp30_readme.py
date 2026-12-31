#!/usr/bin/env python3
"""WP-30: the program of the README compiles and does what it says, and every function that its tables name is in the file that others import."""

import os
from pathlib import Path
import re
import subprocess
import tempfile

from suite import ROOT, SCRIPTS
from vulkan import build, environment

TEXT = (ROOT / "README.md").read_text()
IMPORT = 'use "../../npkvulkan/src/api/npkvulkan_api.npk".*;'
[hello] = re.findall(r"```nitpick\n(.*?)```", TEXT, re.S)
assert IMPORT in hello
with tempfile.TemporaryDirectory(prefix="npkvulkan-readme-") as folder:
    # As if this repository were next to it, under whatever name it is checked out
    (Path(folder) / "npkvulkan").symlink_to(ROOT)
    (Path(folder) / "nitpick").symlink_to(ROOT.parent / "nitpick")
    place = Path(folder) / "mine/src"
    place.mkdir(parents=True)
    (place / "hello.npk").write_text(hello)
    subprocess.run([SCRIPTS / "build.sh", "-o", folder + "/out", place / "hello.npk"], check=True, stdout=subprocess.DEVNULL)
    for level in "O0", "O2":
        done = subprocess.run([f"{folder}/out/hello.{level}", build()], env=os.environ | environment(False))
        assert done.returncode == 255, (level, done.returncode)
        assert subprocess.run([f"{folder}/out/hello.{level}", "/bin/true"]).returncode == 1

api = (ROOT / "src/api/npkvulkan_api.npk").read_text()
rows = "The context|Things|Uploads|Frames|Passes|Commands|Surfaces|Back again|Shaders"
named = {n for row in re.findall(rf"^\| (?:{rows}) \|(.*)", TEXT, re.M) for n in re.findall(r"`(\w+)`", row)}
assert len(named) > 75, len(named)
for name in named:
    modules = [p for p in (ROOT / "src").rglob("*.npk") if re.search(rf"^pub (?:async )?func:{name}\b", p.read_text(), re.M)]
    assert any(re.search(rf'{p.stem}\.npk"\.(\*|{{[^}}]*\b{name}\b)', api) for p in modules), f"{name} is not in the API"
print(f"WP-30 PASS: the README's program does what it says, and the {len(named)} names of its tables are there")
