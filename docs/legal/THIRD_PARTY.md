# Third-Party Dependencies and Licenses

This document is a manually maintained inventory of VAF's direct third-party
dependencies and their licenses. It is **generated and maintained by hand and may
lag the lockfiles** (`requirements.lock`, its server part `requirements-headless.lock`,
`web/package-lock.json`). When in doubt,
the lockfiles and each package's own `LICENSE`/`METADATA` are authoritative.

VAF itself is licensed under **AGPL-3.0-or-later** (see `LICENSE` and `LICENSING.md`).
This inventory covers **direct** dependencies only; transitive dependencies are not
enumerated here. Licenses were taken from the installed `*.dist-info/METADATA`
(Python) and `node_modules/*/package.json` (Node) where available, or from the
package's well-known upstream license otherwise (marked accordingly). Entries that
could not be confirmed are marked `unverified`.

Scope of this file:
- Python runtime deps from `pyproject.toml` `[project.dependencies]` and the named
  `[project.optional-dependencies]` extras.
- Python deps from `requirements.txt` (the canonical full list; the installers take its
  locked versions). It includes
  `requirements-headless.txt`, the set a server install takes; the rows below are the
  union of both files.
- Web UI deps from `web/package.json`.
- WhatsApp bridge deps from `vaf/whatsapp_node/package.json`.
- Runtime vs build/dev tooling are listed separately.

Versions shown are the minimum pins from the source files, not the resolved
lockfile versions.

---

## Known license concerns

These are flagged here for visibility. This document is **not a legal opinion**;
it is engineering documentation to support an informed review.

1. **`html2text` (GPL-3.0) replaced by `markdownify` (MIT) - RESOLVED.** The base
   library previously depended on the GPL-3.0 `html2text` for HTML-to-Markdown
   conversion (used by `webfetch` and the document editor). GPL-3.0 is strong
   copyleft and is incompatible with closed-source/commercial redistribution. It
   has been replaced with `markdownify` (MIT) in `pyproject.toml`, `requirements.txt`,
   and the code, so the base install no longer ships any strong-copyleft runtime
   dependency.

2. **`requirements.lock` regenerated to pin PySide6 (LGPL-3.0), not PyQt6 (GPL-3.0) -
   RESOLVED.** Both `pyproject.toml` (`desktop` extra) and `requirements.txt`
   intentionally specify **PySide6** (LGPL-3.0, weak copyleft) for the Linux Qt
   WebEngine window. The lockfile had drifted and still pinned `pyqt6*` (GPL-3.0);
   it has been regenerated from the current `requirements.txt`, so it now pins
   `pyside6` (+ `shiboken6`) and contains no `pyqt6*`.

---

## Python - runtime dependencies (base library)

Source: `pyproject.toml` `[project.dependencies]` (these are installed by `pip install vaf`).
Also present in `requirements.txt`.

| Package | Min version | License |
|---|---|---|
| typer | >=0.12.0 | MIT |
| rich | >=13.0.0 | MIT |
| prompt_toolkit | >=3.0.0 | BSD-3-Clause |
| textual | >=8.2.8 | MIT |
| psutil | >=5.9.0 | BSD-3-Clause |
| requests | >=2.31.0 | Apache-2.0 |
| httpx | >=0.27.0 | BSD-3-Clause |
| idna | >=3.7,<4 | BSD-3-Clause |
| PyGithub | >=2.1.1 | LGPL-3.0 |
| beautifulsoup4 | >=4.12.0 | MIT |
| markdownify | >=1.0.0 | MIT |
| huggingface_hub[hf_xet] | >=1.1.0 | Apache-2.0 |
| tqdm | >=4.65.0 | MPL-2.0 AND MIT |
| openai | >=1.12.0,<3 | Apache-2.0 |
| anthropic | >=0.18.0 | MIT |
| google-genai | >=1.0.0 | Apache-2.0 |
| inquirer | >=3.1.0 | MIT |
| tzdata | >=2024.1 | Apache-2.0 |
| ruff | >=0.1.0 | MIT |
| jsonschema | >=4.18.0 | MIT |
| mcp | >=1.26.0,<2 | MIT |
| packaging | >=23.0 | Apache-2.0 OR BSD-2-Clause |
| argon2-cffi | >=23.1.0 | MIT |
| keyring | >=24.0.0 | MIT |
| filelock | >=3.12.0 | MIT (Unlicense / public-domain dedication upstream) |
| PyJWT | >=2.8.0 | MIT |
| pyotp | >=2.9.0 | MIT |
| qrcode[pil] | >=7.4.0 | BSD |
| cryptography | >=41.0.0 | Apache-2.0 OR BSD-3-Clause |
| pyrage | >=1.4.0,<2 | MIT |

## Python - runtime dependencies (optional extras)

Source: `pyproject.toml` `[project.optional-dependencies]` and `requirements.txt`. Installed via
`pip install vaf[<extra>]`, `pip install vaf[all]`, or the full
`requirements.txt` installer flow.

### server
| Package | Min version | License |
|---|---|---|
| fastapi | >=0.109.0 | MIT |
| uvicorn[standard] | >=0.53.0 | BSD-3-Clause |
| websockets | >=15.0 | BSD-3-Clause |
| pydantic | >=2.0.0 | MIT |
| sqlalchemy[asyncio] | >=2.0.0 | MIT |
| asyncpg | >=0.29.0 | Apache-2.0 |
| pgvector | >=0.2.0 | MIT |
| numpy | >=1.24.0 | BSD-3-Clause (AND 0BSD, MIT, Zlib, CC0-1.0 for bundled components) |

### mail (mail client engine, see docs/integrations/EMAIL_CLIENT.md)
| Package | Min version | License |
|---|---|---|
| IMAPClient | >=3.0.0 | BSD-3-Clause |
| nh3 | >=0.2.17 | MIT (binds the Rust crate ammonia, MIT OR Apache-2.0) |
| zstandard | >=0.22.0 | BSD-3-Clause (bundles zstd, BSD-3-Clause OR GPL-2.0 dual - used under BSD) |

### discord
| Package | Min version | License |
|---|---|---|
| discord.py | >=2.3.2 | MIT |

### telegram
| Package | Min version | License |
|---|---|---|
| python-telegram-bot | >=21.0 | LGPL-3.0-only |

### desktop
| Package | Min version | License |
|---|---|---|
| pystray | >=0.19.5 | LGPL-3.0 |
| pillow | >=10.0.0 | MIT-CMU (HPND) |
| pywebview | >=4.3.0 | BSD-3-Clause |
| pyobjc-framework-Cocoa (darwin) | >=9.0 | MIT (well-known; not installed in this venv) |
| **PySide6 (linux)** | >=6.7.0 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only (used under **LGPL-3.0**) |
| qtpy (linux) | >=2.0.0 | MIT (well-known; not installed in this venv) |

On a Linux desktop the installer also builds these two for the tray icon, from
`requirements-tray.lock` (exact versions, every file hashed; not part of the extra):

- PyGObject (>=3.50, <3.52), LGPL-2.1-or-later, https://pygobject.gnome.org
- pycairo, LGPL-2.1-only OR MPL-1.1, https://pycairo.readthedocs.io
- the build tools they need, from the same lock, not used at runtime: meson and ninja
  (Apache-2.0), meson-python and pyproject-metadata (MIT)

Note: the `desktop` extra intentionally uses **PySide6 (LGPL-3.0)**, not PyQt6
(GPL-3.0); `requirements.lock` matches this (no `pyqt6*`).

### memory
| Package | Min version | License |
|---|---|---|
| sqlalchemy[asyncio] | >=2.0.0 | MIT |
| asyncpg | >=0.29.0 | Apache-2.0 |
| pgvector | >=0.2.0 | MIT |
| onnxruntime | >=1.16.0 | MIT |
| tokenizers | >=0.15.0 | Apache-2.0 |
| numpy | >=1.24.0 | BSD-3-Clause (AND 0BSD, MIT, Zlib, CC0-1.0 for bundled components) |
| redis | >=5.0.0 | MIT |

### speech
| Package | Min version | License |
|---|---|---|
| SpeechRecognition | >=3.10.0 | BSD-3-Clause |
| pyaudio | >=0.2.14 | MIT |
| sherpa-onnx | >=1.13 | Apache-2.0 |
| faster-whisper | >=1.0.0 | MIT |
| transformers | >=5.0.0 | Apache-2.0 |

### browser (python_version >= 3.11)
| Package | Min version | License |
|---|---|---|
| browser-use | >=0.12.9 | MIT |
| playwright | >=1.49.0 | Apache-2.0 |

### pdf
| Package | Min version | License |
|---|---|---|
| PyPDF2 | >=3.0.0 | BSD-3-Clause |
| pdfplumber | >=0.11.0 | MIT |
| pycryptodome | >=3.15.0 | BSD-2-Clause AND Public Domain |
| pypdfium2 | >=4.30.0 | BSD-3-Clause AND Apache-2.0 (bundles PDFium; its dependency licenses ship in the wheel) |
| pytesseract | >=0.3.10 | Apache-2.0 |

### docs
| Package | Min version | License |
|---|---|---|
| python-docx | >=1.1.0 | MIT |
| openpyxl | >=3.1.3,<3.2 | MIT |
| python-pptx | >=0.6.21 | MIT |

## Python - build / dev / test tooling

Source: `pyproject.toml` `dev` extra and `requirements.txt` testing section.
Not required at runtime.

| Package | Min version | License |
|---|---|---|
| pytest | >=7.0.0 | MIT |
| setuptools | >=77 | MIT |

Note: `ruff` (MIT) is listed under runtime above because VAF invokes it from the
built-in linter tool at runtime, not only as dev tooling.

---

## Web UI (Next.js) - `web/package.json`

VAF Web UI is itself licensed AGPL-3.0-or-later (per `web/package.json`).

### Runtime dependencies
| Package | Range | License |
|---|---|---|
| @monaco-editor/react | ^4.7.0 | MIT |
| chart.js | ^4.5.1 | MIT |
| clsx | ^2.1.0 | MIT |
| dompurify | ^3.5.1 | MPL-2.0 OR Apache-2.0 |
| framer-motion | ^10.18.0 | MIT |
| github-markdown-css | 5.2.0 | MIT |
| graphology | ^0.26.0 | MIT |
| graphology-layout-forceatlas2 | ^0.10.1 | MIT |
| html2pdf.js | ^0.14.0 | MIT |
| lucide-react | ^0.300.0 | ISC |
| mammoth | ^1.12.1 | BSD-2-Clause |
| marked | ^17.0.2 | MIT |
| monaco-editor | ^0.56.0 | MIT |
| next | ^16.4.5 | MIT |
| next-intl | ^4.13.6 | MIT |
| react | ^18 | MIT |
| react-chartjs-2 | ^5.3.1 | MIT |
| react-dom | ^18 | MIT |
| react-markdown | ^10.1.0 | MIT |
| react-pdf | ^10.4.1 | MIT |
| reactflow | ^11.11.4 | MIT |
| remark-gfm | ^4.0.1 | MIT |
| sigma | ^3.0.3 | MIT |
| tailwind-merge | ^2.2.0 | MIT |
| zustand | ^5.0.15 | MIT |

### Build / dev tooling (devDependencies)
| Package | Range | License |
|---|---|---|
| @types/node | ^20 | MIT |
| @types/react | ^18 | MIT |
| @types/react-dom | ^18 | MIT |
| autoprefixer | ^10.5.4 | MIT |
| eslint | ^9.39.2 | MIT |
| eslint-config-next | ^16.4.5 | MIT |
| postcss | ^8.5.23 | MIT |
| tailwindcss | ^3.3.0 | MIT |
| tailwindcss-animate | ^1.0.7 | MIT |
| typescript | ^6 | Apache-2.0 |

Note: the `dev:insecure` script calls `cross-env` (MIT), which `web/package.json` does not
declare; it is not part of any install and is listed here only so the script's use is on record.

Note: `monaco-editor` carries its own copies of DOMPurify (3.4.8 in monaco-editor 0.56.0) and
marked (14.0.0) inside its build, and the code editor runs those, not the npm packages of the
same name. The `dompurify` override in `web/package.json` therefore does not reach the editor;
its copies change only with a monaco-editor update. `tests/test_dependency_manifests_in_sync.py`
pins both copies together with the monaco-editor version, so an update of monaco-editor fails
that test until the copies and their advisories are checked again.

Note: `html2pdf.js` 0.14.0 likewise carries DOMPurify 3.3.1 and jsPDF 4.0.0 inside the bundle
it ships (`dist/html2pdf.js`), and the PDF export runs those. The lock's `jspdf` 4.2.1, the
`dompurify` package and its override do not reach them. `tests/test_dependency_manifests_in_sync.py`
pins both copies with the html2pdf.js version in the same way.

---

## WhatsApp bridge (Node) - `vaf/whatsapp_node/package.json`

Standalone Baileys-based bridge invoked over stdin/stdout JSON IPC.

### Runtime dependencies
| Package | Range | License |
|---|---|---|
| @whiskeysockets/baileys | ^7.3.1 | MIT |

---

## Vendored / in-tree third-party source

Unlike the packages above (installed from PyPI/npm), this is third-party source
copied directly into the VAF tree and shipped as part of the package. Its original
copyright notice and license are retained verbatim in the source file itself, as
the license requires.

| Component | Location | License | Copyright |
|---|---|---|---|
| langid.py | `vaf/vendor/langid/langid.py` | BSD-2-Clause | Copyright 2011 Marco Lui - https://github.com/saffsd/langid.py |

---

## Foreign files shipped inside this repository

Distinct from everything above: these are not fetched by a package manager, they are
checked in, so every clone, source archive and package carries a copy and the notice
requirement applies to us. Their full license texts live in
[licenses/](../../licenses/README.md), except where the file already carries the text
in its own header. `tests/test_shipped_third_party_files.py` fails when a new one
arrives without either.

| File | Origin | License | How the notice is met |
|---|---|---|---|
| `vaf/vendor/langid/langid.py` | https://github.com/saffsd/langid.py | BSD-2-Clause, Copyright 2011 Marco Lui | full text verbatim in the file header |
| `web/public/pdf.worker.min.mjs` | https://github.com/mozilla/pdf.js (`pdfjs-dist`) | Apache-2.0, Copyright 2024 Mozilla Foundation | header notice plus `licenses/pdfjs-dist-Apache-2.0.txt`, because section 4(a) asks for a copy of the license and not a link |
| `vaf/auth/data/common_passwords.txt` | https://github.com/danielmiessler/SecLists (`Passwords/Common-Credentials/xato-net-10-million-passwords-1000000.txt`, commit `c205c36a`): the first 10,000 distinct entries of at least 12 characters, lowercased; `scripts/build_common_passwords.py` rebuilds it byte for byte | MIT, Copyright 2018 Daniel Miessler | origin and license in the file's header plus `licenses/SecLists-MIT.txt`, because MIT asks for the notice in substantial portions. Data, not code: the list is what a new password may not be, and contains vulgar words as such lists do |

Dependencies are deliberately NOT in that folder. Their notice requirements attach to
distributing a copy, and for the Python dependencies VAF distributes none: pip fetches
them onto the user's own machine. They are credited in the tables above instead.

One exception, and it is generated rather than kept by hand: **the PyPI package carries
VAF's web interface already built** (`vaf/web_ui`, the static export of `web/`), and the
minified chunks in it are copies of the bundled npm packages. The release writes their
notices into the same folder as it stages the export, `vaf/web_ui/THIRD_PARTY_NOTICES.txt`
(`scripts/stage_web_ui.py`): every production package of `web/package-lock.json` that the
build installed, with its version, the licence its `package.json` names and the text of
each of its top-level licence, copying and notice files, the third-party notices of code a
package incorporates included (monaco-editor's `ThirdPartyNotices.txt`). On 0.1.0a38 that
was about 290 packages, a handful of them without such a file; the script prints the count
of each release build. Staging refuses when a production package the lockfile does not mark
optional is not installed, so the file cannot leave one out. It lists more than the bundle
contains (native build-time packages too); a list of exactly what the bundler kept would
need a bundler plugin.
A source checkout's own `web/out` gets no such file: there npm fetches the packages onto
the user's own machine and the build runs there, as before.

## Container images and model weights

Not installed from PyPI/npm and therefore absent from the tables above, but pulled
and run as part of a default VAF install, so their licenses belong in this
inventory. Speech recognition is the case that matters: it ships a model, and model
weights carry their own license independent of the code that loads them.

| Component | Where | License | Copyright / source |
|---|---|---|---|
| whisper-asr-webservice (the container) | image `onerahmet/openai-whisper-asr-webservice`, service `vaf-stt` in `docker-compose.memory.yml` | MIT | Copyright (c) 2022 Ahmet Oner & Besim Alibegovic - https://github.com/ahmetoner/whisper-asr-webservice |
| openai-whisper (the ASR engine inside it) | that image's `.venv` | MIT | Copyright (c) 2022 OpenAI - https://github.com/openai/whisper |
| Whisper model weights (`base` by default) | downloaded at first use into the `vaf_stt_models` volume | MIT | OpenAI - "Whisper's code and model weights are released under the MIT License" (upstream README) |
| Piper (the program, `speech_tts_engine = piper`) | release archive `2023.11.14-2` of https://github.com/rhasspy/piper, downloaded at first use into `bin/piper/`; pinned by SHA-256 in `vaf/core/speech_assets_pin.json` | MIT (the repository's LICENSE.md; the archives carry no license file, measured) | Copyright (c) 2022 Michael Hansen - https://github.com/rhasspy/piper. The archive bundles espeak-ng (GPL-3.0-or-later, https://github.com/espeak-ng/espeak-ng) and onnxruntime (MIT, Microsoft), run as a separate program |
| Piper voices (one row each below) | downloaded at first use into `models/voices/` (computer) and on demand into the speech container's volume (container), from one pinned commit of https://huggingface.co/rhasspy/piper-voices; pinned by SHA-256 in `vaf/core/speech_assets_pin.json` and `docker/tts-multilang/models.json`, each with its licence and its `MODEL_CARD` (by digest) | per voice, below; each one checked against the rule below, the model it was fine-tuned from included | the voice's dataset authors, named in its row |
| `en_US-ljspeech-high` | Piper voice; computer (`en`, and the voice that reads every language without one) | LicenseRef-public-domain (the dataset is placed in the public domain by its publisher) | LJ Speech Dataset - https://keithito.com/LJ-Speech-Dataset/; trained from scratch |
| `de_DE-mls-medium` | Piper voice; computer (`de`) | CC-BY-4.0 | Multilingual LibriSpeech (MLS), Vineel Pratap, Qiantong Xu, Anuroop Sriram, Gabriel Synnaeve and Ronan Collobert (2020), derived from LibriVox audiobooks - https://www.openslr.org/94/ (speaker 0 of 236); trained from scratch |
| `fr_FR-mls-medium` | Piper voice; computer (`fr`) | CC-BY-4.0 | Multilingual LibriSpeech (MLS), Vineel Pratap, Qiantong Xu, Anuroop Sriram, Gabriel Synnaeve and Ronan Collobert (2020), derived from LibriVox audiobooks - https://www.openslr.org/94/ (125 speakers); trained from scratch |
| `nl_NL-mls-medium` | Piper voice; computer and container (`nl`) | CC-BY-4.0 | Multilingual LibriSpeech (MLS), Vineel Pratap, Qiantong Xu, Anuroop Sriram, Gabriel Synnaeve and Ronan Collobert (2020), derived from LibriVox audiobooks - https://www.openslr.org/94/ (52 speakers); trained from scratch |
| `es_ES-carlfm-x_low` | Piper voice; computer and container (`es`) | LicenseRef-public-domain (the card's licence) | carlfm01's speech datasets - https://github.com/carlfm01/my-speech-datasets; trained from scratch |
| `it_IT-riccardo-x_low` | Piper voice; computer and container (`it`) | BSD-3-Clause (the M-AILABS licence states BSD-3-Clause conditions in its own wording and permits commercial use; the card only says "See URL") | The M-AILABS Speech Dataset - https://www.caito.de/2019/01/03/the-m-ailabs-speech-dataset/; trained from scratch |
| `is_IS-bui-medium` | Piper voice; computer (`is`) | CC-BY-4.0 (stated on the dataset's page; the card only says "See URL") | Talrómur 1, Atli Þór Sigurgeirsson, Þorsteinn Daði Gunnarsson, Gunnar Thor Örnólfsson, Ragnheiður Þórhallsdóttir, Eydís Huld Magnúsdóttir and Jón Guðnason (Reykjavík University) - https://hdl.handle.net/20.500.12537/104; trained from scratch |
| `sv_SE-nst-medium` | Piper voice; computer (`sv`) | CC0-1.0 | NST Swedish speech synthesis data, Språkbanken at the National Library of Norway - https://www.nb.no/sprakbanken/en/resource-catalogue/oai-nb-no-sbr-17/; trained from scratch by KBLab at the National Library of Sweden |
| `uk_UA-ukrainian_tts-medium` | Piper voice; computer and container (`uk`) | CC0-1.0 | OHF-Voice voice datasets - https://github.com/OHF-Voice/voice-datasets; trained from scratch |
| `kk_KZ-issai-high` | Piper voice; computer (`kk`) | CC-BY-4.0 | KazakhTTS: An Open-Source Kazakh Text-to-Speech Synthesis Dataset, Saida Mussakhojayeva, Aigerim Janaliyeva, Almas Mirzakhmetov, Yerbolat Khassanov and Huseyin Atakan Varol (Interspeech 2021), The Institute of Smart Systems and Artificial Intelligence (ISSAI), Nazarbayev University - https://github.com/IS2AI/Kazakh_TTS; trained from scratch |
| `el_GR-rapunzelina-medium` | Piper voice; computer (`el`) | CC0-1.0 | Greek Single Speaker Speech Dataset - https://www.kaggle.com/datasets/bryanpark/greek-single-speaker-speech-dataset; trained from scratch |
| `de_DE-thorsten-medium` | Piper voice; container (`de`) | CC0-1.0 | Thorsten-Voice, Thorsten Müller - https://github.com/thorstenMueller/Thorsten-Voice; fine-tuned from `nl_BE-rdh-medium` (CC0-1.0, trained from scratch) |
| `en_US-hifi_tts_92-medium` | Piper voice; container (`en`) | CC-BY-4.0 | Hi-Fi Multi-Speaker English TTS Dataset, NVIDIA Corporation (Bakhturina, Lavrukhin, Ginsburg and Zhang, Interspeech 2021), reader 92 Cori Samuel, from LibriVox public-domain audiobooks - https://www.openslr.org/109/; trained from scratch |
| `fr_FR-siwis-medium` | Piper voice; container (`fr`) | CC-BY-4.0 | The SIWIS French Speech Synthesis Database, Junichi Yamagishi, Pierre-Edouard Honnet, Philip Garner and Alexandros Lazaridis - https://datashare.is.ed.ac.uk/handle/10283/2353; fine-tuned from `en_US-hifi_tts_92-medium` (CC-BY-4.0: Hi-Fi Multi-Speaker English TTS Dataset, NVIDIA Corporation, Evelina Bakhturina, Vitaly Lavrukhin, Boris Ginsburg and Yang Zhang, reader 92 Cori Samuel - https://www.openslr.org/109/) |
| `pl_PL-gosia-medium` | Piper voice; container (`pl`) | CC0-1.0 | OHF-Voice voice datasets - https://github.com/OHF-Voice/voice-datasets; fine-tuned from `en_US-hifi_tts_92-medium` (CC-BY-4.0: Hi-Fi Multi-Speaker English TTS Dataset, NVIDIA Corporation, Evelina Bakhturina, Vitaly Lavrukhin, Boris Ginsburg and Yang Zhang, reader 92 Cori Samuel - https://www.openslr.org/109/) |
| `pt_BR-faber-medium` | Piper voice; container (`pt`) | CC0-1.0 | OHF-Voice voice datasets - https://github.com/OHF-Voice/voice-datasets; fine-tuned from `en_US-hifi_tts_92-medium` (CC-BY-4.0: Hi-Fi Multi-Speaker English TTS Dataset, NVIDIA Corporation, Evelina Bakhturina, Vitaly Lavrukhin, Boris Ginsburg and Yang Zhang, reader 92 Cori Samuel - https://www.openslr.org/109/) |
| `ru_RU-dmitri-medium` | Piper voice; container (`ru`) | CC0-1.0 | OHF-Voice voice datasets - https://github.com/OHF-Voice/voice-datasets; fine-tuned from `en_US-hifi_tts_92-medium` (CC-BY-4.0: Hi-Fi Multi-Speaker English TTS Dataset, NVIDIA Corporation, Evelina Bakhturina, Vitaly Lavrukhin, Boris Ginsburg and Yang Zhang, reader 92 Cori Samuel - https://www.openslr.org/109/) |
| `zh_CN-chaowen-medium` | Piper voice; container (`zh`) | CC0-1.0 | OHF-Voice voice datasets - https://github.com/OHF-Voice/voice-datasets; fine-tuned from `en_US-hifi_tts_92-medium` (CC-BY-4.0: Hi-Fi Multi-Speaker English TTS Dataset, NVIDIA Corporation, Evelina Bakhturina, Vitaly Lavrukhin, Boris Ginsburg and Yang Zhang, reader 92 Cori Samuel - https://www.openslr.org/109/) |
| Silero VAD (`silero_vad.onnx`) | downloaded at first use into `models/speaker/` from the k2-fsa/sherpa-onnx release `asr-models`; pinned by SHA-256 in `vaf/core/speech_assets_pin.json` | MIT | Silero Team - https://github.com/snakers4/silero-vad |
| 3D-Speaker ERes2Net speaker model (`3dspeaker_speech_eres2net_sv_en_voxceleb_16k.onnx`) | downloaded at first use into `models/speaker/` from the k2-fsa/sherpa-onnx release `speaker-recongition-models`; pinned by SHA-256 in `vaf/core/speech_assets_pin.json` | Apache-2.0 | Alibaba DAMO Academy, 3D-Speaker - https://github.com/modelscope/3D-Speaker (the licence as stated for `iic/speech_eres2net_sv_en_voxceleb_16k` on ModelScope; trained on VoxCeleb, CC BY 4.0) |
| Smart Turn v3 model weights (`smart-turn-v3.2-cpu.onnx`, ~8 MB int8) | downloaded at first use into `models/speaker/` when `voice_semantic_endpoint_enabled` is on (default off); loader `vaf/core/voice_vad.py`; pinned to a commit and by SHA-256 in `vaf/core/speech_assets_pin.json` | BSD-2-Clause | Pipecat AI - https://huggingface.co/pipecat-ai/smart-turn-v3 (semantic voice turn-end; Whisper-Tiny encoder + linear head) |
| Speech container (`vaf-tts-multilang`) | built LOCALLY from `docker/tts-multilang/Dockerfile`; never published as a prebuilt image. Its Python packages come from `docker/tts-multilang/requirements.lock`, every file hashed | piper-tts: GPL-3.0-or-later, run as a service of its own; flask, werkzeug, jinja2, click, markupsafe, itsdangerous, numpy, protobuf, idna: BSD-3-Clause; flask-cors, onnxruntime, urllib3, six, blinker, pathvalidate, charset-normalizer, setuptools: MIT; requests, flatbuffers, langdetect: Apache-2.0; packaging: Apache-2.0 OR BSD-2-Clause; certifi: MPL-2.0; the Debian packages of the base image under their own licences | https://github.com/OHF-Voice/piper1-gpl and the projects on PyPI |
| Sandbox environment image (`vaf-sandbox-env`) | built LOCALLY from `vaf/assets/sandbox/Dockerfile` by `vaf/core/environment_image.py`; never published as a prebuilt image | aggregate of the components below and the Debian packages of the base image, each under its own licence | Veyllo GmbH (the Dockerfile, AGPL-3.0-or-later) |
| Node.js 24 (in that image) | official release tarball, version-pinned with a sha256 per architecture | MIT (bundled third-party components under their own permissive licences, listed in its `LICENSE`) | OpenJS Foundation and Node.js contributors - https://nodejs.org |
| tinyproxy (in that image; runs the registries proxy) | Debian package | GPL-2.0-or-later | Copyright tinyproxy contributors - https://tinyproxy.github.io |
| chromium-headless-shell (in that image; takes screenshots) | Debian package | BSD-3-Clause (plus the licences of Chromium's bundled components) | The Chromium Authors - https://www.chromium.org |

| vLLM (the optional second local engine) | installed only on request (`vaf engine vllm`) from PyPI into its own environment `bin/vllm/venv`, from the hash-locked list `vaf/core/vllm_requirements.lock` (every package pinned, every file hashed); on an AMD GPU its ROCm build from vLLM's wheel index (https://wheels.vllm.ai/rocm/0.32.0/rocm723), hash-locked in `vaf/core/vllm_requirements_rocm.lock`; never shipped with VAF | Apache-2.0 | The vLLM project - https://github.com/vllm-project/vllm |
| PyTorch and its NVIDIA CUDA libraries (vLLM's dependencies) | installed into the same environment from the same lock, pinned and hashed like vLLM, FlashInfer included (its prebuilt kernel packages are not installed; it builds its kernels at the first start, and on compute capability 9.0 and newer downloads some prebuilt ones from NVIDIA's artifact server at runtime, each checked against checksums pinned in the locked wheel) | PyTorch: BSD-3-Clause; FlashInfer: Apache-2.0; the NVIDIA wheels under NVIDIA's own licence terms, named in their PyPI packages | https://pytorch.org |
| The ROCm builds of vLLM's dependencies (AMD GPUs only) | installed into the same environment from vLLM's ROCm wheel index, pinned and hashed in `vaf/core/vllm_requirements_rocm.lock`; never shipped with VAF | torch, torchvision, torchaudio: BSD-3-Clause; triton: MIT; flash-attn: BSD-3-Clause; amd-aiter: MIT (the LICENSE file in its wheel; its classifier says BSD); amdsmi: MIT (the LICENSE file in its wheel) | https://pytorch.org, https://github.com/triton-lang/triton, https://github.com/Dao-AILab/flash-attention, https://github.com/ROCm/aiter, https://github.com/ROCm/amdsmi |
| Qwen3-4B-AWQ and Qwen3-8B-AWQ model weights (the vLLM engine's `auto` default) | downloaded at first use into the user's Hugging Face cache by `vaf/core/vllm_server.py` | Apache-2.0 | Alibaba Cloud, Qwen team - https://huggingface.co/Qwen/Qwen3-4B-AWQ, https://huggingface.co/Qwen/Qwen3-8B-AWQ |

The vLLM environment is like the sandbox image in that VAF never distributes it: the user's
own pip installs it on the user's own machine, and VAF runs it as a separate program
(a subprocess on the local port, no code linkage).

The sandbox environment image is built on the user's own machine and never distributed by VAF: tinyproxy is GPL-2.0-or-later and runs there as a separate program next to the other packages (an aggregate, no code linkage), the same position as KasmVNC in the browser image. Publishing a prebuilt image would mean shipping the licence texts and the corresponding source with it.

The three speech-to-text rows are MIT and the Smart Turn v3 weights are BSD-2-Clause,
so shipping and commercial use are unrestricted beyond retaining the notices above
(both licenses ask for nothing more). The speech-to-text licenses were read from the running container
(`/app/LICENCE`, `/app/pyproject.toml`, and the `openai_whisper-*.dist-info`
license file) rather than from upstream documentation, so this row states what the
image actually contains.

**The rule this row establishes, because model weights are the easy thing to get
wrong:** VAF ships and offers only weights under MIT, Apache-2.0, BSD, CC-BY-4.0,
CC0-1.0 or a public-domain dedication (`ALLOWED_WEIGHT_LICENCES` in
`vaf/core/speech_pin.py`; CC0 and public domain impose no condition at all, strictly less
than CC-BY-4.0). Weights carrying a non-commercial clause, a share-alike term, a revenue
threshold, a registration requirement or any other use restriction are neither shipped
nor offered, because VAF is distributed under the AGPL (which forbids adding such
restrictions downstream) and is also licensed commercially. **A fine-tuned model carries
the licence of the model it started from**, whatever its own dataset allows: its
weights are a derivative of the base's weights. This is not hypothetical: the
openWakeWord weights are excluded in `.gitignore` for exactly this reason
(CC-BY-NC-SA-4.0); CrisperWhisper 2.0 was evaluated and rejected on the same ground in
August 2026; and the Piper voice `en_US-lessac` is licensed for non-commercial use only
("released under a license for non-commercial use only", excluding the development of
voice synthesis products), so neither it nor any voice fine-tuned from it is offered,
although many of those voices name CC0 data of their own. The two bases Piper voices
may start from are `en_US-hifi_tts_92-medium` (CC-BY-4.0) and `nl_BE-rdh-medium`
(CC0-1.0), both trained from scratch (`CLEAN_BASES`). The licence column of a voice
fine-tuned from `en_US-hifi_tts_92-medium` names its own dataset's licence; the base's
CC-BY-4.0 applies as well, so its row credits the Hi-Fi TTS dataset too, and the manifest
records that in the voice's `note`. A voice whose card names no
licence ("See URL") is offered only when the page it points to states one on the list.
The pin script (`scripts/pin_speech_assets.py`) refuses a voice without a reviewed entry,
and `tests/test_speech_assets_pin.py` keeps the rows above and the manifest in step.

---

## Notes and caveats

- **Qt binding in `requirements.lock`:** the lockfile pins **PySide6 (LGPL-3.0)**
  and `shiboken6`, matching `pyproject.toml`/`requirements.txt`; it contains no
  `pyqt6*` (GPL-3.0).
- **Dual/multi-licensed packages** (e.g. `cryptography`, `PySide6`, `numpy`,
  `pycryptodome`) are used under the most permissive applicable option; the table
  records the upstream-declared expression.
- **System tools** required at runtime but installed outside Python/Node (Git,
  Poppler, Tesseract, Docker) are out of scope for this dependency inventory; see
  `requirements.txt` and the setup docs for those. Model weights are NOT out of
  scope, whatever the mechanism that fetches them: see the container-and-weights
  section above, which exists because "pulled by Hugging Face" used to excuse the
  whole model stack from being inventoried at all.
- Packages marked "well-known; not installed in this venv" had their license
  taken from the documented upstream license rather than a local `METADATA`
  file, because they were not present in the inspected environment (platform- or
  install-specific).
