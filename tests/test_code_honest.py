"""The Code Agent says what happened: an import of nothing is an error, a refused step is not done, the whole diff can be read."""
import re

import pytest

from hub.agents.code import commands as cmd
from hub.agents.code import imports
from hub.agents.code.report import PAGE_CHARS, diff_parts, next_page, parse_approval, render_diff_page
from hub.agents.code.tools import build_changes
from hub.interfaces.telegram.buttons import buttons_for
from test_code_plan import FakeLLM, TWO_STEPS, make_app, project, run, step_patch  # noqa: F401


def patch(root, **files):
    """The changes of a patch that writes these files, already applied (the check looks at the patched files)."""
    edits = [{"path": p, "action": "replace" if (root / p).exists() else "create", "content": text} for p, text in files["files"].items()]
    changes, errors, _ = build_changes(root, edits, allow_shrink=True)
    assert not errors
    for change in changes:
        (root / change["path"]).write_text(change["new_text"])
    return changes


@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_WORKSPACE_ROOTS", str(tmp_path))
    root = tmp_path / "proj"
    (root / "app").mkdir(parents=True)
    (root / "app" / "__init__.py").write_text("")
    (root / "app" / "core.py").write_text("X = 1\n")
    (root / "utils.py").write_text("def plus(a, b):\n    return a + b\n")
    (root / "main.py").write_text("import json\n\nprint(json.dumps(1))\n")
    return root


# --------------------------------------------------------------------- Python imports
@pytest.mark.parametrize("code, wrong", [
    ("from utlis import plus\n", "utlis"),
    ("import json, utlis\n", "utlis"),
    ("from app.croe import X\n", "app.croe"),
    ("import app.croe\n", "app.croe"),
])
def test_an_import_of_nothing_is_an_error(here, code, wrong):
    found = imports.missing_imports(here, patch(here, files={"main.py": code}))
    assert found and not found["ok"] and not found["skipped"] and f"`{wrong}`" in found["output"] and "main.py:1" in found["output"]


def test_a_near_name_is_suggested(here):
    assert "`utils`" in imports.missing_imports(here, patch(here, files={"main.py": "import utlis\n"}))["output"]


def test_a_relative_import_of_nothing_is_an_error(here):
    found = imports.missing_imports(here, patch(here, files={"app/new.py": "from .croe import X\nfrom .core import X as Y\nfrom . import core\n"}))
    assert "app/new.py:1" in found["output"] and "new.py:2" not in found["output"]


@pytest.mark.parametrize("files", [
    {"main.py": "import json\nimport os.path\nfrom utils import plus\nfrom app.core import X\nfrom app import core\n"},
    {"main.py": "import helper\n", "helper.py": "Y = 1\n"},                                  # made by the same patch
    {"app/run.py": "import core\n"},                                                       # next to the script
    {"main.py": "import pytest\n"},                                                        # installed
    {"main.py": "import pygame\nimport cv2\n"},                                            # well known: not installed, not wrong
    {"main.py": "import zorblax\n", "requirements.txt": "zorblax>=1\n"},                   # declared by the patch
    {"main.py": "import zorb\n", "requirements.txt": "python-zorb\n"},                     # the package is called otherwise
    {"main.py": "try:\n    import zorblax\nexcept ImportError:\n    zorblax = None\n"},
    {"main.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import zorblax\n"},
    {"main.py": "text = '''\nimport zorblax\n'''\n"},
])
def test_imports_that_are_fine(here, files):
    assert imports.missing_imports(here, patch(here, files=files)) is None


def test_what_the_project_already_imported_is_not_the_patchs_fault(here):
    (here / "old.py").write_text("import zorblax\n")
    assert imports.missing_imports(here, patch(here, files={"main.py": "import zorblax\n"})) is None
    (here / "old.py").unlink()
    (here / "main.py").write_text("import zorblax\n\nprint(1)\n")
    assert imports.missing_imports(here, patch(here, files={"main.py": "import zorblax\n\nprint(2)\n"})) is None


def test_a_folder_named_like_a_library_is_not_the_library(here):
    (here / "app" / "packaging").mkdir()                              # installed next to pytest
    (here / "app" / "packaging" / "tool.py").write_text("")
    assert imports.missing_imports(here, patch(here, files={"main.py": "from packaging.version import Version\n"})) is None
    (here / "telegram").mkdir()
    (here / "telegram" / "bot.py").write_text("")
    assert imports.missing_imports(here, patch(here, files={"main.py": "import telegram.ext\n"})) is None


def test_an_install_command_explains_the_library(here):
    changes = patch(here, files={"main.py": "import zorblax\n"})
    assert imports.missing_imports(here, changes, ["pip install zorblax"]) is None
    assert imports.missing_imports(here, changes, ["python main.py"])


# --------------------------------------------------------------------- JavaScript
def test_a_relative_js_import_of_nothing_is_an_error(here):
    (here / "web").mkdir()
    (here / "web" / "tool.ts").write_text("export const a = 1\n")
    (here / "web" / "ui").mkdir()
    (here / "web" / "ui" / "index.js").write_text("")
    good = "const a = require('./tool');\nimport b from './ui';\nimport './tool.js';\nimport React from 'react';\n// see require('./gone')\n"
    assert imports.missing_imports(here, patch(here, files={"web/a.js": good})) is None
    found = imports.missing_imports(here, patch(here, files={"web/a.js": good + "const c = require('./utils');\n"}))
    assert "web/a.js:6" in found["output"] and "./utils" in found["output"]


@pytest.mark.parametrize("output, fault", [
    ("Error: Cannot find module './utils'\nRequire stack:", True),
    ("Error [ERR_MODULE_NOT_FOUND]: Cannot find module 'C:\\proj\\utils.js' imported from C:\\proj\\a.js", True),
    ("Error: Cannot find module 'express'", False),
    ("Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'express' imported from /p/a.js", False),
    ("Error: Cannot find module '/p/node_modules/vite/bin/vite.js'", False),
])
def test_a_missing_file_is_not_a_missing_package(tmp_path, monkeypatch, output, fault):
    (tmp_path / "a.js").write_text("")
    monkeypatch.setattr(cmd, "argv_for", lambda *a: (["node", "a.js"], ""))
    monkeypatch.setattr(cmd, "run_process", lambda *a: (1, output, 0.1))
    result = cmd.run_command(cmd.classify_command("node a.js", tmp_path), tmp_path, 5)
    assert result["ok"] is not fault and result["skipped"] is not fault


def test_a_wrong_import_is_repaired_before_the_page_and_never_called_done(project, tmp_path):  # noqa: F811
    from test_code_plan import ADD_ONLY
    bad = step_patch(ADD_ONLY, "from utlis import minus\n\n\n" + ADD_ONLY)
    good = step_patch(ADD_ONLY, ADD_ONLY + "\n\ndef sub(a, b):\n    return a - b\n")
    llm = FakeLLM([], [bad, good])
    reply, asked = run(make_app(llm, tmp_path), "thêm hàm sub vào src/calc.py", ["y"])
    assert len(llm.step_prompts) == 2 and "utlis" in llm.step_prompts[1] and "utlis" not in asked[0]
    assert "hoàn tất" in reply.splitlines()[0]


# --------------------------------------------------------------------- a step the model did not do
@pytest.mark.parametrize("answer", [
    {"analysis": "Tôi không thể làm việc này vì thiếu quyền truy cập."},
    {"analysis": "Cần xem thêm cấu hình trước khi làm."},
    {"analysis": "Không thể thêm vì hàm add đã có lỗi từ trước."},
])
def test_a_refused_step_is_not_ticked(project, tmp_path, answer):  # noqa: F811
    nothing = {"plan": [], "risks": [], "edits": [], **answer}
    llm = FakeLLM([{"steps": [TWO_STEPS["steps"][0]]}], [nothing] * 4)
    reply, _ = run(make_app(llm, tmp_path), "plan thêm sub", ["y"])
    assert "0/1 bước xong" in reply and "✅ 1/1" not in reply and answer["analysis"][:30] in reply


@pytest.mark.parametrize("answer", [
    {"analysis": "Hàm sub nằm trong calc.", "already_done": True},
    {"analysis": "Bước này đã được làm xong ở bước trước, không cần sửa gì."},
])
def test_a_step_that_was_done_before_is_ticked(project, tmp_path, answer):  # noqa: F811
    nothing = {"plan": [], "risks": [], "edits": [], **answer}
    reply, _ = run(make_app(FakeLLM([{"steps": [TWO_STEPS["steps"][0]]}], [nothing]), tmp_path), "plan thêm sub", ["y"])
    assert "1/1 bước xong" in reply


# --------------------------------------------------------------------- the whole diff
LONG = "\n".join(f"+line {i:04d} " + "x" * 20 for i in range(600))
STATE = {"changes": [{"path": "big.py", "diff": LONG}, {"path": "b.py", "diff": "+one\n+two"}]}


def walk(answers):
    where, pages = (1, 1), []
    for answer in answers:
        where = next_page(STATE, where if pages else None, answer)
        pages.append(render_diff_page(STATE, *where))
    return pages


def test_every_line_can_be_read():
    count = len(diff_parts(LONG))
    pages = walk(["diff"] + ["diff tiếp"] * count)
    seen = re.findall(r"line (\d{4})", "".join(pages))
    assert [int(n) for n in seen] == list(range(600))
    assert f"phần 1/{count}" in pages[0] and "diff tiếp" in pages[0] and all(len(p) < 3900 for p in pages)
    assert "Diff file 2/2: b.py" in pages[-1]                       # after the last part: the next file
    assert "phần 3/" in walk(["diff 1.3"])[0] and "phần 3/" in walk(["diff 1 3"])[0]
    assert f"phần {count}/{count}" in walk(["diff 1.99"])[0] and "Diff file 2/2" in walk(["diff 9"])[0]


def test_one_endless_line_can_be_read():
    parts = diff_parts("+" + "a" * (PAGE_CHARS * 2) + "END")
    assert len(parts) == 3 and "END" in parts[-1] and all(len(p) <= PAGE_CHARS for p in parts)
    assert "".join(parts).count("a") == PAGE_CHARS * 2


@pytest.mark.parametrize("answer", ["diff", "diff 2", "diff 2.3", "diff 2 3", "diff tiếp", "diff tiep", "Diff Tiếp."])
def test_diff_answers_never_approve_or_cancel(answer):
    assert parse_approval(answer)[0] == "diff"


def test_buttons_walk_through_a_long_diff():
    first = buttons_for(render_diff_page(STATE, 1, 1))
    assert [a for row in first for _, a in row] == ["y", "n", "diff tiếp", "diff 2"]
    assert [a for row in buttons_for(render_diff_page(STATE, 2, 1)) for _, a in row] == ["y", "n", "diff 1"]


def test_reading_many_pages_does_not_cancel_the_patch(project, tmp_path):  # noqa: F811
    from test_code_plan import ADD_ONLY
    llm = FakeLLM([], [step_patch(ADD_ONLY, ADD_ONLY + "\n\ndef sub(a, b):\n    return a - b\n")])
    reply, _ = run(make_app(llm, tmp_path), "thêm hàm sub vào src/calc.py", ["diff"] * 15 + ["y"])
    assert "hoàn tất" in reply.splitlines()[0] and "def sub" in (project / "src" / "calc.py").read_text()
