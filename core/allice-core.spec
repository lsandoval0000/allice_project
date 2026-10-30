# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the frozen sidecar — **onedir**, never onefile.

Run it from ``core/``::

    uv run pyinstaller allice-core.spec

Output (pinned below, so the plain command is enough)::

    core/dist-sidecar/allice-core/allice-core.exe   # plus the site-packages/ tree beside it
    core/dist-sidecar/allice-sandbox.exe            # the skill sandbox's own onefile entry

Why onedir (R-005): a onefile build re-extracts the whole tree to ``%TEMP%\\_MEIxxxx`` on **every**
launch. With the CUDA wheels that is gigabytes against the supervisor's 20 s ``CONNECT_CEILING``
(``src-tauri/src/sidecar.rs``), so the installer ships the directory instead and Tauri copies it
through ``bundle.resources`` into ``$RESOURCE/sidecar/``.

**The tree is the installer's CPU shape (R-020).** NSIS cannot carry the CUDA payload (``makensis``
died with ``Internal compiler error #12345: error mmapping file ...`` against a 3.13 GB tree whose
``site-packages/nvidia`` alone is 2 456.3 MB), so this spec does **not** ship the ``nvidia-*`` wheels
and does **not** bundle ``onnxruntime/capi/onnxruntime_providers_cuda.dll``. What remains can offer
``CPUExecutionProvider`` only, and ctranslate2 has no CUDA runtime to link: standalone, the sidecar
runs whisper on ``cpu``/``int8`` with the ``(CPU fallback: degraded)`` detail. The 2 456.3 MB
payload is downloaded later (node 4.2) and made visible to ``register_cuda_libraries`` at run time.
The CPU *wheel* is deliberately not swapped in: ``core/pyproject.toml``'s
``exclude-dependencies = ["onnxruntime"]`` exists because the two distributions collide in
``site-packages``, so "CPU onnxruntime" here means *the shipped ORT can only offer the CPU
provider*, never a second venv or a lockfile change.

Three things this file must never do:

* build ``--windowed``/``--noconsole``: stdout is the ``ALICE_PORT=<n>`` handshake, and a build
  without a console has no stdout at all (the supervisor would restart a healthy process forever).
  The console window is suppressed by the Rust spawn (``CREATE_NO_WINDOW``), not by the freeze;
* rely on static analysis alone for the ML stack: ``onnxruntime-gpu``, ``ctranslate2``,
  ``fastembed``, ``kokoro-onnx`` and ``misaki`` load DLLs and data files that a bytecode scan
  cannot see, which is what ``collect_all`` is for;
* make the sandbox child a *copy of this app*. ``allice-sandbox`` is a **separate** onefile build of
  ``allice_core/skills/_sandbox_entry.py`` with no project data in it: frozen, ``sys.executable`` is
  ``allice-core.exe``, so without a launcher of its own every skill run would start a second server
  (see ``skills/sandbox.py``'s ``interpreter_executable``).
"""

from pathlib import Path

from PyInstaller.config import CONF
from PyInstaller.utils.hooks import collect_all, collect_data_files, copy_metadata

# ---------------------------------------------------------------------------------------------
# Output layout: `uv run pyinstaller allice-core.spec` must land on the documented path without
# extra CLI flags. `COLLECT` reads CONF["distpath"] when it assembles, i.e. after this file runs.
# ---------------------------------------------------------------------------------------------
SPEC_DIR = Path(SPECPATH)
CONF["distpath"] = str(SPEC_DIR / "dist-sidecar")

APP_NAME = "allice-core"
ENTRY_SCRIPT = "allice_entry.py"

#: The skill sandbox's child, built as its **own** onefile executable (node 4.5). It is analysed
#: from the source file, so PyInstaller runs it as ``__main__`` (``_sandbox_entry.py``'s guard) and
#: pulls in nothing but the stdlib — no ``allice_core`` package, no project data, no ML stack. A
#: frozen sidecar cannot use ``sys.executable`` for the child (that is ``allice-core.exe``, i.e. a
#: second server), so this exe is the child's interpreter.
SANDBOX_SCRIPT = "allice_core/skills/_sandbox_entry.py"
SANDBOX_NAME = "allice-sandbox"

#: Name of the directory that holds everything except the executable. See the `EXE` call below:
#: `site-packages` is the one name both `ruff` and `mypy` skip by default, which keeps this
#: generated tree out of `core/`'s lint and type gates.
CONTENTS_DIRNAME = "site-packages"

# ---------------------------------------------------------------------------------------------
# Packages whose data files, DLLs and lazily-imported submodules PyInstaller cannot infer.
#
# - onnxruntime / ctranslate2: the inference engines. The CUDA *provider* DLL of onnxruntime is
#   filtered out below (R-020); the shared provider and the CPU kernels stay.
# - fastembed / kokoro_onnx / misaki / phonemizer / espeakng_loader: the embedding and speech
#   stacks, plus espeak-ng's native library and its ~10 MB `espeak-ng-data` tree.
# - faster-whisper's decoder (`av`) and tokenizer (`tokenizers`).
# - sounddevice: the PortAudio DLL it ships beside `sounddevice.py`.
# - pywinauto / comtypes / pyautogui / cv2 / mss / pyperclip: the Windows automation and webcam
#   paths, all imported lazily inside methods (SP-6/SP-7).
# - sqlite_vec: `vec0.dll`, loaded by path from the package directory (SP-5 memory).
#
# `nvidia` is deliberately **absent** (R-020): it is 2 456.3 MB of cuBLAS/cuDNN/cuFFT/cuRAND, it is
# what made `makensis` fail, and the installer cannot carry it. `voice/stt.py` registers the payload
# the download puts under `%APPDATA%\Allice\payload\cuda\<version>\nvidia` at run time instead.
# ---------------------------------------------------------------------------------------------
COLLECT_ALL = (
    "onnxruntime",
    "ctranslate2",
    # faster-whisper ships its own VAD graph under `faster_whisper/assets/`, loaded by path during
    # `WhisperModel` warm-up — measured: without it every whisper attempt fails with
    # `NO_SUCHFILE ...\faster_whisper\assets\silero_vad_v6.onnx` and STT never starts.
    "faster_whisper",
    "fastembed",
    "kokoro_onnx",
    "misaki",
    "phonemizer",
    "espeakng_loader",
    "sounddevice",
    "pywinauto",
    "comtypes",
    "cv2",
    "pyautogui",
    "mss",
    "pyperclip",
    "sqlite_vec",
    "av",
    "tokenizers",
)

# Distributions that read their own version (or metadata) through `importlib.metadata`. Without
# the `.dist-info` directory those lookups raise `PackageNotFoundError` at import time.
COPY_METADATA = (
    "onnxruntime-gpu",
    "ctranslate2",
    "fastembed",
    "faster-whisper",
    "kokoro-onnx",
    "misaki",
    "phonemizer",
    "espeakng-loader",
    "huggingface-hub",
    "tokenizers",
    "av",
    "numpy",
    "opencv-python-headless",
    "pillow",
    "sqlite-vec",
    "sounddevice",
    "pywinauto",
    "comtypes",
    "pyautogui",
    "pyperclip",
    "mss",
    "pywin32",
    "pyyaml",
    "pydantic",
    "pydantic-core",
    "pydantic-ai-slim",
    "fastapi",
    "starlette",
    "uvicorn",
    "anyio",
    "openai",
    "anthropic",
    "tiktoken",
    # Version lookups at import time (measured, not guessed): `genai_prices` reads its own version
    # in `__init__`, `click` powers uvicorn's CLI, `griffelib` (the `griffe` import name) inspects
    # docstrings for pydantic-ai, `logfire_api`/`pydantic-graph` are pydantic-ai's own deps and
    # `hf-xet` is huggingface-hub's.
    "genai-prices",
    "click",
    "griffelib",
    "logfire-api",
    "pydantic-graph",
    "hf-xet",
    "opentelemetry-api",
)

datas: list[tuple[str, str]] = []
binaries: list[tuple[str, str]] = []
hiddenimports: list[str] = []


def is_source(path: str) -> bool:
    """True for a Python source or stub file.

    Applied to the `collect_all` tables only: with `include_py_files=False` they still carry
    `.pyi` stubs, which the bundle does not need.

    It is deliberately **not** applied to the whole `Analysis`: OpenCV is collected in source form
    by PyInstaller's own hook (`module_collection_mode = "py"`) because its loader executes
    `config.py`/`config-3.py` by path, so `<contents>/cv2/` keeps its `.py` files and `import cv2`
    keeps working. That residue is harmless because the contents directory is named
    `site-packages`, which both `ruff` and `mypy` skip (see `CONTENTS_DIRNAME`).
    """
    return path.endswith((".py", ".pyi"))


for package in COLLECT_ALL:
    # `collect_all` warns and returns empty lists for a package that is not installed, so a
    # machine without the CUDA wheels can still freeze a CPU-only build instead of failing here.
    #
    # `include_py_files=False` on purpose: the code lives in the PYZ archive, and copying third
    # party `.py` sources into the contents directory would add ~950 foreign files to the bundle
    # for no benefit (their `.pyi` stubs still arrive, and are dropped by `is_source` below).
    # Packages that locate data through `__file__` still work: PyInstaller sets `__file__` to
    # `<bundle>/<package>/...`, which is exactly where the collected DLLs and data directories are.
    package_datas, package_binaries, package_hiddenimports = collect_all(
        package, include_py_files=False
    )
    datas += [entry for entry in package_datas if not is_source(entry[0])]
    binaries += package_binaries
    hiddenimports += package_hiddenimports
    hiddenimports.append(package)

# The package's own data files. `allice_core/memory/db.py` reads `schema.sql` relative to
# `__file__`, which points inside the bundle once frozen, and PyInstaller has no hook for this
# project's package — measured: without this line the frozen exe dies at import with
# `FileNotFoundError: ...\_internal\allice_core\memory\schema.sql`.
datas += collect_data_files("allice_core")

for distribution in COPY_METADATA:
    try:
        datas += copy_metadata(distribution)
    except Exception as error:  # noqa: BLE001 - a missing dist-info is a warning, not a stop
        print(f"allice-core.spec: no metadata for {distribution} ({error})")

# The one ONNX Runtime binary the CPU shape must not carry (R-020). `collect_all("onnxruntime")`
# returns it as a *binary*, and PyInstaller would happily bundle it; without it ORT's
# `get_available_providers()` no longer offers `CUDAExecutionProvider`, which is exactly the shape
# the installer ships. Filtered on the **basename** rather than the package, so the same rule
# catches a copy any other `collect_all` table happens to contribute.
CUDA_PROVIDER_DLL = "onnxruntime_providers_cuda.dll"
binaries = [entry for entry in binaries if Path(entry[0]).name != CUDA_PROVIDER_DLL]
datas = [entry for entry in datas if Path(entry[0]).name != CUDA_PROVIDER_DLL]

# Imported by name at run time, so no static edge exists to follow.
hiddenimports += [
    # uvicorn selects its loop, HTTP protocol and lifespan implementation through `importlib`.
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    # CPython's sqlite3 extension is loaded as a module by the stdlib hook; the vec0 loadable
    # extension beside it is collected above.
    "sqlite3",
    "encodings.idna",
]

# Heavy or development-only trees that must never reach the shipped bundle. Nothing in the app
# imports them; PyInstaller's own tooling and the test/type-check stack are the only reason they
# are installed at all.
EXCLUDES = [
    "PyInstaller",
    "pytest",
    "mypy",
    "ruff",
    "IPython",
    "matplotlib",
    "pandas",
    "scipy",
    "torch",
    "tensorflow",
    "PyQt5",
    "PyQt6",
    "PySide2",
    "PySide6",
    "wx",
    "tkinter",
    "pydoc_data",
]

analysis = Analysis(
    [ENTRY_SCRIPT],
    pathex=[str(SPEC_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=0,
)

# PyInstaller's own `hook-onnxruntime.py` collects the package's dynamic libraries **inside**
# `Analysis`, so filtering the tables above is not enough — the hook's entries arrive afterwards.
# The assembled TOC is the only place a basename filter is complete, and a missed one is 324.8 MB
# of CUDA provider in an installer that cannot hold it (measured: the first CPU-shape build still
# carried it, 752.4 MB instead of 427.6 MB).
analysis.binaries = [
    entry for entry in analysis.binaries if Path(entry[0]).name != CUDA_PROVIDER_DLL
]
analysis.datas = [entry for entry in analysis.datas if Path(entry[0]).name != CUDA_PROVIDER_DLL]

pyz = PYZ(analysis.pure)

# `console=True` is the point: stdout carries the `ALICE_PORT=<n>` handshake, and `--windowed` /
# `--noconsole` would remove the streams the supervisor parses. The console *window* is suppressed
# by the Rust spawn (`CREATE_NO_WINDOW`), never by the freeze.
#
# `contents_directory="site-packages"` instead of PyInstaller's `_internal` for one measured
# reason: the onedir tree lives under `core/`, where `uv run ruff check .` and `uv run mypy .` walk
# every Python file they find — and OpenCV *must* keep its `.py` sources on disk (its loader execs
# `config.py`/`config-3.py` by path). Both tools skip a directory named `site-packages` by default
# (`mypy/find_sources.py:117`, ruff's default `file_resolver.exclude`), so the generated tree stops
# poisoning two gates that have nothing to do with it. The exe still finds it: PyInstaller patches
# the bootloader with the name it is given.
exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    contents_directory=CONTENTS_DIRNAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # No `upx`: it corrupts several of the CUDA/ONNX DLLs and saves little next to them.
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=APP_NAME,
)

# ---------------------------------------------------------------------------------------------
# The skill sandbox's own entry (node 4.5, R-020).
#
# A frozen sidecar has no interpreter to hand the child: `sys.executable` is `allice-core.exe`, so
# launching `_sandbox_entry.py` by path would start a second server (its stdout answers the
# protocol with `ALICE_PORT=<n>` and the run ends as a timeout that names nothing). This second,
# deliberately separate build is the child: `_sandbox_entry.py` executed **as a script** from a
# onefile exe, so `__name__ == "__main__"` and nothing but the stdlib is inside it.
#
# Why onefile here and onedir above: this tree is ~10 MB of stdlib and has no ML payload to
# re-extract, so the per-run `%TEMP%\_MEIxxxx` cost is acceptable and the artifact can sit beside
# `allice-core.exe` and ship through the same `bundle.resources` map. Why no `COLLECT`: onefile.
#
# `binaries`/`datas`/`hiddenimports` are empty **on purpose** — reusing the sidecar's tables would
# bundle onnxruntime, cv2, pywin32 and the rest into a process whose whole point is that it can
# import none of them. `EXCLUDES` is reused only to keep the dev/test stack out of the archive.
# ---------------------------------------------------------------------------------------------
sandbox_analysis = Analysis(
    [SANDBOX_SCRIPT],
    pathex=[str(SPEC_DIR)],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=0,
)

sandbox_pyz = PYZ(sandbox_analysis.pure)

# Onefile: no `exclude_binaries`, and `binaries`/`datas` are handed to the EXE (which embeds them)
# instead of to a COLLECT. `console=True` for the same reason as the sidecar — stdout/stdin are the
# capability RPC, and the window is suppressed by the parent's `CREATE_NO_WINDOW`.
sandbox_exe = EXE(
    sandbox_pyz,
    sandbox_analysis.scripts,
    sandbox_analysis.binaries,
    sandbox_analysis.datas,
    [],
    name=SANDBOX_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
