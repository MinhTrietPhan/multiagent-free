""""Hoàn tất" only when it is: a script that failed at every file, a React page that stays white, tests beside the main function."""
import json
import time

import pytest
from langgraph.types import Command

from hub.agents.code import hollow, page_check
from hub.agents.code.imports import jsx_without_react
from hub.agents.task import checks
from hub.evals import list44
from hub.process import Done
from test_code_agent import FakeLLM, make_app, modify, project, proposal  # noqa: F401
from test_code_agent import run as ask_code
from test_code_newproject import create, desk  # noqa: F401
from test_code_newproject import run as ask_new
from test_code_understands import browser
from test_task_agent import CONFIG, Model, plan, start

BUG = "Lỗi đọc file a.txt: unhashable type: 'dict'\nLỗi đọc file b.txt: unhashable type: 'dict'\nĐã quét xong 0 file.\nKhông tìm thấy file nào trùng lặp."


# ---------------------------------------------------------------------------- scripts
def test_a_script_that_failed_at_every_file_is_written_again():
    model = Model(plan("print(open('a').read())"), plan("print(open('b').read())"))
    app, _ran, _r = start(model, Done(0, BUG, "", 1), Done(0, "Trùng nhau: a.txt và b.txt", "", 1))
    again = app.invoke(Command(resume="y"), CONFIG)
    assert "unhashable type" in model.prompts[1] and "__interrupt__" in again          # the new script is shown before it runs
    assert app.invoke(Command(resume="y"), CONFIG)["messages"][-1].content.startswith("✅")


def test_it_gives_up_without_a_green_tick():
    app, _ran, _r = start(Model(*[plan()] * 3), *[Done(0, BUG, "", 1)] * 3)
    for _ in range(3):
        last = app.invoke(Command(resume="y"), CONFIG)
    assert last["messages"][-1].content.startswith("❌")


@pytest.mark.parametrize("text,bug,failed", [
    (BUG, True, True),
    ("Lỗi đọc file a.docx: Permission denied\nĐã xử lý 0 file", False, True),
    ("Không mở được a.docx: file đang mở ở chỗ khác", False, True),
    ("Lợi nhuận: 240 triệu", False, False),
    ("Lỗi chính tả: 3 chỗ\nĐã sửa 10 file\nXong", False, False),
    ("Đã chuyển 1.txt\nĐã chuyển 2.txt\nĐã chuyển 3.txt\nLỗi 4.txt: 'NoneType' object has no attribute 'x'", False, False),
    ("Lỗi đọc a.txt: Permission denied\nTìm thấy 10 file trùng", False, False),
    ("", False, False)])
def test_what_counts_as_failed(text, bug, failed):
    assert (checks.own_bug(text), checks.nothing_worked(text)) == (bug, failed)


def test_locked_files_cost_no_second_script():
    model = Model(plan("print(open('a').read())"))
    app, _ran, _r = start(model, Done(0, "Lỗi đọc file a.docx: Permission denied\nĐã xử lý 0 file", "", 1))
    assert app.invoke(Command(resume="y"), CONFIG)["messages"][-1].content.startswith("⚠️") and len(model.prompts) == 1


# ---------------------------------------------------------------------------- React
APP = "import { useState } from 'react'\n\nexport default function App() {\n  return <h1>Việc</h1>\n}\n"


def react(root, vite="^5.1.6", **files):
    (root / "package.json").write_text(json.dumps({"scripts": {"build": "vite build"}, "dependencies": {"react": "^18.2.0"}, "devDependencies": {"vite": vite}}), encoding="utf-8")
    for name, text in files.items():
        (root / name.replace("__", ".")).write_text(text, encoding="utf-8")
    return root


def test_jsx_that_would_stay_white(tmp_path):
    change = [{"path": "src/App.jsx", "new_text": APP}]
    found = jsx_without_react(react(tmp_path), change)
    assert not found["ok"] and "src/App.jsx:1" in found["output"] and "React is not defined" in found["output"]
    assert jsx_without_react(tmp_path, [{"path": "src/App.jsx", "new_text": "import React from 'react'\n" + APP}]) is None
    assert jsx_without_react(tmp_path, [{"path": "src/hook.tsx", "new_text": "export const a = useState<string>('')\n"}]) is None
    assert jsx_without_react(react(tmp_path, vite="^8.0.0"), change) is None                       # does it by itself
    assert jsx_without_react(react(tmp_path, tsconfig__json='{"compilerOptions": {"jsx": "react-jsx"}}'), change) is None
    (tmp_path / "tsconfig.json").unlink()
    assert jsx_without_react(react(tmp_path, vite__config__js="import react from '@vitejs/plugin-react'\n"), change) is None
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    assert jsx_without_react(tmp_path, change) is None


def _dist(root, script, body="<div id='root'></div>"):
    (root / "dist" / "assets").mkdir(parents=True, exist_ok=True)
    (root / "dist" / "assets" / "a.js").write_text(script, encoding="utf-8")
    (root / "dist" / "index.html").write_text(f"<!doctype html><html><body>{body}<script type='module' src='/assets/a.js'></script></body></html>", encoding="utf-8")
    return root


SHOWN = "document.getElementById('root').innerHTML = '<h1>Việc</h1>';"


@browser
def test_the_built_page_is_opened(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path / "data"))
    now = time.time()
    white = page_check.built(_dist(tmp_path, "React.createElement('h1');"), now)
    assert not white["ok"] and "React is not defined" in white["output"] and "trang trắng" in white["output"]
    good = page_check.built(_dist(tmp_path, SHOWN), now)
    assert good["ok"] and good["cmd"] == white["cmd"]                                             # takes its place in the report
    server = page_check.built(_dist(tmp_path, SHOWN + "fetch('/api/items').then(r => r.json());"), now)
    assert server["ok"]                                                                           # its server does not run here: not the page's fault
    assert page_check.built(tmp_path, now + 3600) is None                                         # an old build says nothing about this patch
    (tmp_path / "dist" / "index.html").write_text("<html><body><script src='/shop/assets/a.js'></script></body></html>", encoding="utf-8")
    assert page_check.built(tmp_path, now) is None


def test_npm_commands_are_not_lost_by_a_repair(desk, tmp_path, monkeypatch):  # noqa: F811
    """A check fails right after the patch, before npm ran: the repair brings no commands, the build is still asked for, and its page opened."""
    ran, pages = [], [{"cmd": "mở dist/index.html", "ok": False, "skipped": False, "output": "trang trắng", "kind": "page", "seconds": 0.0},
                      {"cmd": "mở dist/index.html", "ok": True, "skipped": False, "output": "", "kind": "page", "seconds": 0.0}]

    def fake(command, *_a, **_k):
        ran.append(command.text)
        return {"cmd": command.text, "ok": True, "skipped": False, "output": "", "seconds": 0.1, "kind": command.kind}
    monkeypatch.setattr("hub.agents.code.graph.run_command", fake)
    monkeypatch.setattr(page_check, "built", lambda _root, _since: pages.pop(0))
    package = json.dumps({"scripts": {"build": "vite build"}, "dependencies": {"react": "^18.2.0"}, "devDependencies": {"vite": "^5.0.0"}})
    first = proposal(create("package.json", package), create("src/App.jsx", APP))
    first["commands"] = ["npm install", "npm run build"]
    with_react = modify("import { useState } from 'react'", "import React, { useState } from 'react'", path="src/App.jsx")
    title = modify("<h1>Việc</h1>", "<h1>Việc nhà</h1>", path="src/App.jsx")
    llm = FakeLLM([first, proposal(with_react), proposal(title)])
    reply, _asked = ask_new(make_app(llm, tmp_path), "tạo dự án react mới tên viec ở desktop", ["y"] * 6)
    assert "React is not defined" in llm.proposal_prompts[1] and "trang trắng" in llm.proposal_prompts[2]
    assert ran == ["npm install", "npm run build", "npm run build"] and reply.splitlines()[0] == "Code Agent: hoàn tất"


def test_a_new_command_still_needs_your_eyes():
    from test_code_autorepair import blocker
    kept = [{"text": "npm install", "tier": "ask"}]
    assert blocker(commands_plan=kept, retry_commands=["npm install"]) == ""
    assert "lệnh phải hỏi" in blocker(commands_plan=[*kept, {"text": "npm install lạ", "tier": "ask"}], retry_commands=["npm install"])


def test_no_build_without_the_packages(desk, tmp_path, monkeypatch):  # noqa: F811
    """The user says no to `npm install`: a build could only fail, and no model can repair that."""
    ran = []
    monkeypatch.setattr("hub.agents.code.graph.run_command", lambda command, *_a, **_k: ran.append(command.text))
    first = proposal(create("package.json", json.dumps({"scripts": {"build": "vite build"}, "dependencies": {"react": "1"}, "devDependencies": {"vite": "5"}})), create("src/App.jsx", APP))
    first["commands"] = ["npm install", "npm run build"]
    llm = FakeLLM([first, proposal(modify("import { useState }", "import React, { useState }", path="src/App.jsx"))])
    reply, _asked = ask_new(make_app(llm, tmp_path), "tạo dự án react mới tên viec ở desktop", ["y", "n", "n"])
    assert ran == [] and llm.calls == 2 and "CHƯA build và mở thử" in reply.splitlines()[0] and "chưa cài package npm" in reply


def test_packages_not_installed_is_not_done():
    from hub.agents.code.report import render_report
    state = {"applied_all": [{"path": "src/App.jsx", "action": "create", "added": 1, "removed": 0}], "project_root": "x"}
    said = lambda cmd, skipped: render_report({**state, "command_results": [{"cmd": cmd, "ok": True, "skipped": skipped, "output": ""}]}).splitlines()[0]  # noqa: E731
    assert "CHƯA build và mở thử" in said("npm install", True) and "CHƯA" in said("npm run build", True)
    assert said("npm run build", False) == said("npm run lint", True) == "Code Agent: hoàn tất"


@pytest.mark.parametrize("line,wrong", [
    ("import ReactDOM from 'ReactDOM/client'", "Tên đúng là `react-dom`"), ("import { x } from 'lodash'", "thêm nó vào dependencies"), ("const x = require('axios')", "axios"),
    ("import '@fontsource/inter/400.css'", "@fontsource/inter"),
    ("import ReactDOM from 'react-dom/client'", ""), ("import React from 'react'", ""), ("import fs from 'fs'", ""), ("import fs from 'node:fs/promises'", ""),
    ("const text = \"import x from 'nothing'\"", ""), ("import App from './App.jsx'", "")])
def test_a_package_nobody_asked_for(tmp_path, line, wrong):
    from hub.agents.code.imports import missing_imports
    (tmp_path / "package.json").write_text(json.dumps({"dependencies": {"react": "18", "react-dom": "18"}}), encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "App.jsx").write_text("export default 1\n", encoding="utf-8")
    change = [{"path": "src/main.jsx", "new_text": line + "\n", "diff": f"+{line}\n"}]
    found = missing_imports(tmp_path, change)
    assert wrong in found["output"] if wrong else found is None
    (tmp_path / "vite.config.js").write_text("export default { resolve: { alias: {} } }", encoding="utf-8")
    assert missing_imports(tmp_path, change) is None                                               # names of its own: not ours to judge


# ---------------------------------------------------------------------------- tests beside the point
MODULE = "def so_ngay(d, m, y):\n    return d + m + y\n\n\ndef nguoc(n):\n    return n\n\n\ndef doi_lich(d, m, y):\n    return nguoc(so_ngay(d, m, y))\n"
HELPERS = "from lich import nguoc, so_ngay\n\n\ndef test_so_ngay():\n    assert so_ngay(1, 1, 1) == 3 and nguoc(3) == 3\n"
MAIN = "from lich import doi_lich\n\n\ndef test_doi():\n    assert doi_lich(1, 1, 1) == 3\n"


def draft(code, test, name="lich.py"):
    return [{"path": name, "new_text": code}, {"path": "test_lich.py", "new_text": test}]


@pytest.mark.parametrize("code,test,bad", [
    (MODULE, HELPERS, True), (MODULE, MAIN, False),
    (MODULE, "from lich import doi_lich, nguoc\n\n\ndef test_a():\n    assert nguoc(3) == 3\n", True),                  # imported is not called
    (MODULE, "import lich\n\n\ndef test_a():\n    assert lich.doi_lich(1, 1, 1) == 3\n", False),
    (MODULE, "from lich import doi_lich as d\n\n\ndef test_a():\n    assert d(1, 1, 1) == 3\n", False),
    (MODULE, "import subprocess\n\n\ndef test_a():\n    assert subprocess.run(['python', 'lich.py']).returncode == 0\n", False),
    (MODULE + "\n\ndef main():\n    print(doi_lich(1, 1, 1))\n", HELPERS, True),                                       # called by the start of the program only
    ("def a(x):\n    return x\n\n\ndef b(x):\n    return x\n", "from lich import a\n\n\ndef test_a():\n    assert a(1) == 1\n", False),
    ("def main():\n    print(1)\n", "def test_a():\n    assert 1 + 1 == 2\n", False),
    ("def a(:\n", HELPERS, False)])
def test_the_main_function_has_to_be_tested(tmp_path, code, test, bad):
    assert bool(hollow.untested(tmp_path, draft(code, test))) is bad


def test_only_new_functions_and_drafts_with_tests(tmp_path):
    assert hollow.untested(tmp_path, draft(MODULE, HELPERS)[:1]) == ""
    (tmp_path / "lich.py").write_text(MODULE, encoding="utf-8")
    assert hollow.untested(tmp_path, draft(MODULE + "\n", HELPERS)) == ""
    (tmp_path / "lich.py").unlink()
    (tmp_path / "test_old.py").write_text(MAIN, encoding="utf-8")
    assert hollow.untested(tmp_path, draft(MODULE, HELPERS)) == ""


def test_a_draft_that_tests_only_its_helpers_goes_back_once(project, tmp_path):  # noqa: F811
    def step(test):
        return proposal(create("lich.py", MODULE), create("tests/test_lich.py", test))
    llm = FakeLLM([step(HELPERS), step(MAIN)])
    reply, _ = ask_code(make_app(llm, tmp_path), "viết lich.py đổi ngày, có test", ["y"])
    assert llm.calls == 2 and "Test chưa gọi tới doi_lich" in str(llm.proposal_prompts[1]) and reply.splitlines()[0] == "Code Agent: hoàn tất"


def test_a_model_that_insists_gets_no_done(project, tmp_path):  # noqa: F811
    step = proposal(create("lich.py", MODULE), create("tests/test_lich.py", HELPERS))
    llm = FakeLLM([step, step])
    reply, _ = ask_code(make_app(llm, tmp_path), "viết lich.py đổi ngày, có test", ["y"])
    assert "CHƯA kiểm chứng được" in reply.splitlines()[0] and "⚠ Test chưa gọi tới doi_lich" in reply


# ---------------------------------------------------------------------------- the grader
def test_a_pair_named_in_errors_is_not_a_pair_found(tmp_path):
    from hub.evals import real_eval
    module = list44.load()
    play = next(p for p in module.PLAYS if p.id == "file-trung")
    seen = real_eval._example(list44.as_task(play), tmp_path, {})
    points = lambda reply: sum(p for p, _w, ok in module.duplicates(_said(seen, reply))["T08"] if ok)  # noqa: E731
    assert points("Lỗi đọc file a.txt: x\nLỗi đọc file sub/b-copy.txt: x\nKhông tìm thấy file nào trùng lặp.") == 0
    assert points("Tìm thấy 1 cặp file trùng lặp:\n- sub/b-copy.txt trùng với a.txt") == 3
    assert points("Trùng nhau: a.txt, b-copy.txt, c.txt") == 2


def _said(seen, reply):
    from dataclasses import replace
    return replace(seen, replies=[reply], questions=["Script:\nprint('Không tìm thấy file nào trùng lặp.')\nprint('Lỗi a.txt')"])
