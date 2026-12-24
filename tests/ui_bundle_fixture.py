# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A folder in the shape of the web interface's static export, for the tests that serve one.

Not a test module: tests import it (`from ui_bundle_fixture import make_bundle`), like
server_app. The shape is the one `next build` with `output: 'export'` writes into web/out
(measured on the real export): `<page>.html` per route, `<page>.txt` and
`<page>/__next.*.txt` client payloads, `404.html`, the assets under `_next/static/`, and the
files of `public/` at the top.
"""
from pathlib import Path

# Script tags as the export writes them: external with async/src, inline, and the RSC pushes;
# the preload link Next.js writes for a chunk (rel="preload" as="script"), a modulepreload, and
# an inline script whose text holds the string '<script>' (data, not a tag).
PAGE = (
    '<!DOCTYPE html><html lang="de" class="light"><head><meta charSet="utf-8"/>'
    '<link rel="stylesheet" href="/_next/static/chunks/app.css"/>'
    '<link rel="preload" as="script" fetchPriority="low" href="/_next/static/chunks/21.js"/>'
    '<link rel="modulepreload" href="/_next/static/chunks/m.js"/>'
    '<script src="/_next/static/chunks/main.js" async=""></script>'
    '<script src="/_next/static/chunks/page.js" async=""></script></head>'
    '<body class="antialiased"><script>try{if(localStorage.getItem(\'vaf_theme\'))'
    '{}}catch(e){}</script><div>{label}</div>'
    '<script>(self.__next_f=self.__next_f||[]).push([0])</script>'
    '<script>self.__next_f.push([1,"page {label}"])</script>'
    '<script>var tag = \'<script>\';</script></body></html>'
)


def make_bundle(root: Path, *, login: bool = True) -> Path:
    """Write the fixture export into ``root`` and return it."""
    root.mkdir(parents=True, exist_ok=True)
    pages = ["index", "mail", "memory", "settings", "404"] + (["login"] if login else [])
    for name in pages:
        (root / f"{name}.html").write_text(PAGE.replace("{label}", name), encoding="utf-8")
        (root / f"{name}.txt").write_text(f"0:payload {name}\n", encoding="utf-8")
    (root / "login").mkdir(exist_ok=True)
    (root / "login" / "__next._tree.txt").write_text("0:tree login\n", encoding="utf-8")
    chunks = root / "_next" / "static" / "chunks"
    chunks.mkdir(parents=True, exist_ok=True)
    # Large and repetitive, like a real chunk, so gzip has something to do.
    (chunks / "main.js").write_text("function a(){return document.title}" * 4000,
                                    encoding="utf-8")
    (chunks / "page.js").write_text("console.log('page');", encoding="utf-8")
    (chunks / "app.css").write_text("body{margin:0}", encoding="utf-8")
    (root / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    (root / "pdf.worker.min.mjs").write_text("export{};", encoding="utf-8")
    (root / ".env").write_text("SECRET=1\n", encoding="utf-8")
    return root


def use_custom_bundle(monkeypatch, own: Path, custom: Path) -> None:
    """Serve ``custom`` as someone's own folder (`web_ui_dir`), with ``own`` as VAF's."""
    from vaf.core.config import Config
    from vaf.harness import ui_bundle
    use_bundle(monkeypatch, own)
    real_get = Config.get.__func__
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, key, default=None: str(custom) if key == ui_bundle.CONFIG_KEY
        else real_get(cls, key, default)))


def use_bundle(monkeypatch, root: Path) -> None:
    """Serve ``root`` as VAF's own folder, with no custom folder configured and no build."""
    from vaf.core.config import Config
    from vaf.harness import ui_bundle
    monkeypatch.setattr(ui_bundle, "own_bundle_dir", lambda: root)
    real_get = Config.get.__func__

    def _get(cls, key, default=None):
        if key == ui_bundle.CONFIG_KEY:
            return ""
        return real_get(cls, key, default)

    monkeypatch.setattr(Config, "get", classmethod(_get))
    monkeypatch.setitem(ui_bundle._build, "state", "idle")
